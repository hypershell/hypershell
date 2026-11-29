# SPDX-FileCopyrightText: 2026 Geoffrey Lentner
# SPDX-License-Identifier: Apache-2.0

"""
Connect to server and run tasks.

Example:
    >>> from hypershell.client import run_client
    >>> run_client(num_threads=4, address=('<IP ADDRESS>', 8080), auth='<secret>')

Embed a `ClientThread` in your application directly. Call `stop()` to stop early.
Clients cannot connect to a remote machine unless you set the server's `bind` address
to 0.0.0.0 (as opposed to localhost which is the default).

Example:
    >>> from hypershell.client import ClientThread
    >>> client_thread = ClientThread.new(num_threads=4, address=('<IP ADDRESS>', 8080), auth='<secret>')

Note:
    In order for the `ClientThread` to actively monitor the state set by `stop` and
    halt execution (a requirement because of how CPython does threading), the implementation
    uses a finite state machine. *You should not instantiate this machine directly*.

Warning:
    Because the `ClientThread` checks state actively to decide whether to halt, it may take
    some few moments before it shutsdown on its own. If your main program exits,
    the thread will be stopped regardless because it runs as a `daemon`.
"""


# Type annotations
from __future__ import annotations
from typing import List, Tuple, Optional, Callable, Dict, IO, Type, Final
from types import TracebackType

# Standard libs
import os
import sys
import json
import ssl
import time
import random
import functools
from enum import Enum
from datetime import datetime, timedelta
from queue import Queue, Empty as QueueEmpty, Full as QueueFull
from threading import Lock
from subprocess import Popen, TimeoutExpired
from socket import gaierror
from dataclasses import dataclass
from collections import defaultdict
from itertools import islice
from multiprocessing import AuthenticationError, cpu_count

# External libs
from cmdkit.app import Application, exit_status
from cmdkit.cli import Interface, ArgumentError
from cmdkit.config import Namespace, Configuration, ConfigurationError

# Internal libs
from hypershell.data.model import (Task, serialize_tasks, deserialize_tasks, zone_name,
                                   TASK_TEMPLATE_ERROR, TASK_RESOURCE_ERROR)
from hypershell.core.heartbeat import Heartbeat, ClientState
from hypershell.core.config import (default, config, load_task_env, SSH_GROUPS, resolve_auth, refuse_key_option,
                                    AUTH_ENV, is_key_variable, config_seconds, blame, client_host)
from hypershell.core.config_schema import Kind, read_value
from hypershell.core.fsm import State, StateMachine
from hypershell.core.pretty_print import format_bytes
from hypershell.core.resource import check_resources, clear_processes, CPU_COUNT, MEMORY_TOTAL
from hypershell.core.types import parse_bytes, serialize, deserialize, ranged
from hypershell.core.thread import Thread, join_waking
from hypershell.core.signal import check_signal, SIGNAL_MAP, SIGUSR1, SIGUSR2, SIGINT
from hypershell.core.logging import HOSTNAME, INSTANCE, Logger
from hypershell.core.template import Template, DEFAULT_TEMPLATE
from hypershell.core import io as output_io
from hypershell.core.tls import TLSConfig, from_namespace as tls_from_namespace
from hypershell.core.queue import (QueueClient, QueueConfig, QueueVersionError, PROTOCOL,
                                   DEFAULT_REMOTE_TIMEOUT, DEFAULT_LOCAL_TIMEOUT)
from hypershell.core.dispatch import build_version
from hypershell.core.exceptions import (handle_exception, handle_disconnect,
                                        handle_address_unknown, HostAddressInfo, get_shared_exception_mapping,
                                        ReadingMixin, reading)

# Public interface
__all__ = ['run_client', 'ClientThread', 'ClientApp', 'ClientInfo',
           'DEFAULT_BUNDLESIZE', 'DEFAULT_BUNDLEWAIT', 'DEFAULT_TEMPLATE',
           'DEFAULT_NUM_THREADS', 'DEFAULT_NUM_TASKS',  # DEFAULT_NUM_TASKS for backwards compatibility
           'DEFAULT_DELAY', 'DEFAULT_SIGNALWAIT',
           'DEFAULT_HEARTRATE', 'DEFAULT_HOST', 'DEFAULT_PORT', 'DEFAULT_AUTH',
           'set_client_standalone', 'advertised_size']

# Initialize logger
log = Logger.with_name(__name__)


# NOTE:
# The UNIX signal facility works on stand-alone server/client, but when running a LocalCluster with
# a client as a local thread, the USR1/USR2 signals prevent clients from sending the proper finalization
# messages. This flag is set by LocalCluster to prevent greedy client-side shutdown behavior.
CLIENT_STANDALONE_MODE: bool = True


def set_client_standalone(mode: bool) -> None:
    """Set global flag to prevent greedy shutdown from USR1/USR2 signals."""
    global CLIENT_STANDALONE_MODE
    CLIENT_STANDALONE_MODE = mode


@dataclass
class ClientInfo:
    """Client instance ID/hostname and task ID mapping."""

    client_id: str
    client_host: str
    task_ids: List[str]

    @classmethod
    def from_dict(cls: Type[ClientInfo], data: dict) -> ClientInfo:
        """Initialize from existing dictionary."""
        return cls(**data)

    def to_dict(self: ClientInfo) -> dict:
        """Export to dictionary."""
        return {'client_id': self.client_id, 'client_host': self.client_host, 'task_ids': self.task_ids}

    def pack(self: ClientInfo) -> bytes:
        """Serialize data."""
        return serialize(self.to_dict())

    @classmethod
    def unpack_or_none(cls: Type[ClientInfo], data: bytes) -> Optional[ClientInfo]:
        """Deserialize from raw `data`."""
        info = deserialize(data)
        if info is None:
            return None
        else:
            return cls.from_dict(info)

    @classmethod
    def from_tasks(cls: Type[ClientInfo], tasks: List[Task]) -> ClientInfo:
        """Initialize from list of existing Task instances."""
        return cls(client_id=INSTANCE, client_host=HOSTNAME,
                   task_ids=[task.id for task in tasks])

    def transpose(self: ClientInfo) -> List[Dict[str, str]]:
        """Represent as list of dicts for database update."""
        return [{'id': task_id, 'client_id': self.client_id, 'client_host': self.client_host}
                for task_id in self.task_ids]


class SchedulerState(State, Enum):
    """Finite states for scheduler."""
    START = 0
    REQUEST = 1
    UNPACK = 2
    PUT_CONFIRM = 3
    POP_TASK = 4
    PUT_LOCAL = 5
    FINAL = 6
    HALT = 7


class TaskCount:
    """The number of tasks a client has received and its collector has not yet taken, shared by its threads.

    The client's scheduler raises it when a reply brings tasks; its collector lowers it as it takes each
    finished task. At zero the client has no task running or waiting to start.
    """

    def __init__(self: TaskCount) -> None:
        """Start at zero."""
        self.lock = Lock()
        self.value = 0

    def add(self: TaskCount, count: int) -> None:
        """Raise the count by `count` (negative to lower it)."""
        with self.lock:
            self.value += count


class ClientScheduler(StateMachine):
    """Request task bundles from server and schedule locally."""

    queue: QueueClient
    local: Queue[Optional[Task]]
    bundle: List[dict]
    client_info: Optional[bytes]
    no_confirm: bool
    timeout: Optional[timedelta]
    bundlesize: Optional[int]
    zone: Optional[str]
    inflight: Optional[TaskCount]

    previous_received: datetime

    task: Task
    tasks: Optional[List[Task]]

    state = SchedulerState.START
    states = SchedulerState

    def __init__(self: ClientScheduler,
                 queue: QueueClient,
                 local: Queue[Optional[Task]],
                 no_confirm: bool = False,
                 timeout: int = None,
                 bundlesize: Optional[int] = None,
                 zone: Optional[str] = None,
                 inflight: Optional[TaskCount] = None) -> None:
        """Assign remote queue client and local task queue; `bundlesize` is the size advertised (or None).

        Tasks received are added to `inflight` when given.
        """
        self.queue = queue
        self.local = local
        self.bundlesize = bundlesize
        self.zone = zone
        self.inflight = inflight
        self.bundle = []
        self.tasks = []
        self.client_info = None
        self.no_confirm = no_confirm
        self.timeout = None if not timeout else timedelta(seconds=timeout)
        self.previous_received = datetime.now()

    @functools.cached_property
    def actions(self: ClientScheduler) -> Dict[SchedulerState, Callable[[], SchedulerState]]:
        return {
            SchedulerState.START: self.start,
            SchedulerState.REQUEST: self.request_bundle,
            SchedulerState.UNPACK: self.unpack_bundle,
            SchedulerState.PUT_CONFIRM: self.put_confirm,
            SchedulerState.POP_TASK: self.pop_task,
            SchedulerState.PUT_LOCAL: self.put_local,
            SchedulerState.FINAL: self.finalize,
        }

    def start(self: ClientScheduler) -> SchedulerState:
        """Jump to REQUEST state."""
        timeout_label = self.timeout or 'no'
        log.debug(f'Started (scheduler: {timeout_label} timeout)')
        self.previous_received = datetime.now()  # NOTE: idle time counts from start, not construction
        return SchedulerState.REQUEST

    def request_text(self: ClientScheduler) -> str:
        """The work request: who this client is, the zone it serves and the size it asks for."""
        return json.dumps({'protocol': PROTOCOL, 'client': INSTANCE, 'host': HOSTNAME, 'zone': self.zone,
                           'size': self.bundlesize, 'wait': DEFAULT_REMOTE_TIMEOUT})

    def request_bundle(self: ClientScheduler) -> SchedulerState:
        """Request the next task bundle from the server (the server bounds the wait)."""
        if (signal := check_signal()) in (SIGUSR1, SIGUSR2) and CLIENT_STANDALONE_MODE:
            log.warning(f'Signal interrupt ({SIGNAL_MAP[signal]})')
            return SchedulerState.FINAL
        reply = json.loads(self.queue.dispatcher.request(self.request_text()))
        if 'error' in reply or reply.get('protocol') != PROTOCOL:
            raise QueueVersionError(f'Server refused the work request (server protocol {reply.get("protocol")}, '
                                    f'client protocol {PROTOCOL}): {reply.get("message")} '
                                    f'(server {reply.get("server_version")}, client {build_version()})')
        if reply['tasks']:
            if self.inflight is not None:
                self.inflight.add(len(reply['tasks']))
            self.bundle = reply['tasks']
            self.previous_received = datetime.now()
            return SchedulerState.UNPACK
        if reply.get('shutdown'):
            log.debug('Disconnect received')
            return SchedulerState.FINAL
        waited = datetime.now() - self.previous_received
        if self.timeout is None or waited < self.timeout:
            return SchedulerState.REQUEST
        else:
            log.debug(f'Timeout reached ({waited})')
            return SchedulerState.FINAL

    def unpack_bundle(self: ClientScheduler) -> SchedulerState:
        """Unpack latest bundle of tasks."""
        self.tasks = [Task.from_json(record) for record in self.bundle]
        log.debug(f'Received {len(self.tasks)} tasks ({HOSTNAME}: {INSTANCE})')
        if not self.no_confirm:
            self.client_info = ClientInfo.from_tasks(self.tasks).pack()
            return SchedulerState.PUT_CONFIRM
        else:
            return SchedulerState.POP_TASK

    def put_confirm(self: ClientScheduler) -> SchedulerState:
        """Put confirmation details back on remote queue."""
        try:
            self.queue.confirmed.put(self.client_info, timeout=DEFAULT_REMOTE_TIMEOUT)
            log.debug(f'Confirmed {len(self.tasks)} tasks ({HOSTNAME}: {INSTANCE})')
            return SchedulerState.POP_TASK
        except QueueFull:
            return SchedulerState.PUT_CONFIRM

    def pop_task(self: ClientScheduler) -> SchedulerState:
        """Pop next task off current task list."""
        try:
            self.task = self.tasks.pop(0)
            return SchedulerState.PUT_LOCAL
        except IndexError:
            return SchedulerState.REQUEST

    def put_local(self: ClientScheduler) -> SchedulerState:
        """Put latest task on the local task queue."""
        try:
            self.local.put(self.task, timeout=DEFAULT_LOCAL_TIMEOUT)
            return SchedulerState.POP_TASK
        except QueueFull:
            return SchedulerState.PUT_LOCAL

    @staticmethod
    def finalize() -> SchedulerState:
        """Stop scheduler."""
        log.debug('Done (scheduler)')
        return SchedulerState.HALT


class ClientSchedulerThread(Thread):
    """Run client scheduler in dedicated thread."""

    def __init__(self: ClientSchedulerThread,
                 queue: QueueClient,
                 local: Queue[Optional[bytes]],
                 no_confirm: bool = False,
                 timeout: Optional[int] = None,
                 bundlesize: Optional[int] = None,
                 zone: Optional[str] = None,
                 inflight: Optional[TaskCount] = None) -> None:
        """Initialize machine."""
        super().__init__(name='hypershell-client-scheduler')
        self.machine = ClientScheduler(queue=queue, local=local, no_confirm=no_confirm, timeout=timeout,
                                       bundlesize=bundlesize, zone=zone, inflight=inflight)

    def run_with_exceptions(self: ClientSchedulerThread) -> None:
        """Run machine."""
        self.machine.run()

    def stop(self: ClientSchedulerThread, wait: bool = False, timeout: Optional[int] = None) -> None:
        """Stop machine."""
        log.warning('Stopping (scheduler)')
        self.machine.halt()
        super().stop(wait=wait, timeout=timeout)


DEFAULT_BUNDLESIZE: Final[int] = default.client.bundlesize
"""Default size of task bundles."""

DEFAULT_BUNDLEWAIT: Final[int] = default.client.bundlewait
"""Default waiting period before forcing task bundle push."""


def advertised_size(value: Optional[int], base: Configuration = config) -> Optional[int]:
    """
    The bundle size a client advertises to the server, or None to let the server choose.

    An explicit `value` (the command line) is advertised; otherwise the configured
    ``client.bundlesize`` is, when any layer above the built-in default sets it (a file or the
    environment, in any of its forms: ``bundlesize``, ``bundlesize_env``, ``bundlesize_eval``),
    even to the default's value. The built-in default advertises nothing. A configured value that
    is not a whole number raises `ConfigurationError` naming the key and where it came from, never
    the value (an ``_eval`` value is command output).
    """
    if value is not None:
        return value
    form = next((name for name in ('bundlesize', 'bundlesize_env', 'bundlesize_eval')
                 if _source(base, 'client', name) not in (None, 'default')), None)
    if form is None:
        return None
    configured = base.client.bundlesize
    if isinstance(configured, int) and not isinstance(configured, bool):
        return configured
    try:
        if configured is None:
            raise ValueError(f'{form} names a variable that is not set')
        return read_value(Kind.INT, str(configured))
    except ValueError:
        raise ConfigurationError(f'client.bundlesize: expected a whole number '
                                 f'({blame(base, "client", form)})') from None


def _source(base: Configuration, *varpath: str) -> Optional[str]:
    """The layer that sets `varpath`, or None; a form another layer displaced is not set."""
    try:
        return base.which(*varpath)
    except KeyError:
        return None


class CollectorState(State, Enum):
    """Finite states of collector."""
    START = 0
    GET_LOCAL = 1
    CHECK_BUNDLE = 2
    PACK_BUNDLE = 3
    PUT_REMOTE = 4
    FINAL = 5
    HALT = 6


class ClientCollector(StateMachine):
    """Collect finished tasks and bundle for outgoing queue."""

    tasks: List[Task]
    bundle: Optional[bytes]

    queue: QueueClient
    local: Queue[Optional[Task]]

    bundlesize: int
    bundlewait: int
    previous_send: datetime
    inflight: Optional[TaskCount]
    keeper: Optional[output_io.SpoolKeeper]

    state = CollectorState.START
    states = CollectorState

    def __init__(self: ClientCollector, queue: QueueClient, local: Queue[Optional[Task]],
                 bundlesize: int = DEFAULT_BUNDLESIZE, bundlewait: int = DEFAULT_BUNDLEWAIT,
                 inflight: Optional[TaskCount] = None, keeper: Optional[output_io.SpoolKeeper] = None) -> None:
        """Collect tasks from local queue of finished tasks and push them to the server.

        With `inflight`, each task taken is removed from it, and a partial bundle is returned at once
        when it reaches zero (nothing left running or waiting to start). With `keeper`, the tasks of
        each bundle handed to the server are reported to it, so it may remove their spool files.
        """
        self.tasks = []
        self.bundle = None
        self.local = local
        self.queue = queue
        self.bundlesize = bundlesize
        self.bundlewait = bundlewait
        self.inflight = inflight
        self.keeper = keeper

    @functools.cached_property
    def actions(self: ClientCollector) -> Dict[CollectorState, Callable[[], CollectorState]]:
        return {
            CollectorState.START: self.start,
            CollectorState.GET_LOCAL: self.get_local,
            CollectorState.CHECK_BUNDLE: self.check_bundle,
            CollectorState.PACK_BUNDLE: self.pack_bundle,
            CollectorState.PUT_REMOTE: self.put_remote,
            CollectorState.FINAL: self.finalize,
        }

    def start(self: ClientCollector) -> CollectorState:
        """Jump to GET_LOCAL state."""
        log.debug('Started (collector)')
        self.previous_send = datetime.now()
        return CollectorState.GET_LOCAL

    def get_local(self: ClientCollector) -> CollectorState:
        """Get the next task from the local completed task queue."""
        try:
            task = self.local.get(timeout=DEFAULT_LOCAL_TIMEOUT)
            self.local.task_done()
            if task:
                self.tasks.append(task)
                if self.inflight is not None:
                    self.inflight.add(-1)
                return CollectorState.CHECK_BUNDLE
            else:
                return CollectorState.FINAL
        except QueueEmpty:
            return CollectorState.CHECK_BUNDLE

    def check_bundle(self: ClientCollector) -> CollectorState:
        """Check state of task bundle and proceed with return if necessary."""
        wait_time = (datetime.now() - self.previous_send)
        since_last = wait_time.total_seconds()
        if len(self.tasks) >= self.bundlesize:
            log.trace(f'Bundle size reached ({len(self.tasks)} tasks)')
            return CollectorState.PACK_BUNDLE
        elif self.tasks and self.inflight is not None and self.inflight.value == 0:
            log.trace(f'Client idle - returning {len(self.tasks)} tasks')
            return CollectorState.PACK_BUNDLE
        elif since_last >= self.bundlewait:
            log.trace(f'Bundle wait exceeded ({wait_time})')
            return CollectorState.PACK_BUNDLE
        else:
            return CollectorState.GET_LOCAL

    def pack_bundle(self: ClientCollector) -> CollectorState:
        """Pack tasks into bundle before pushing back to server."""
        self.bundle = serialize_tasks(self.tasks)
        return CollectorState.PUT_REMOTE

    def put_remote(self: ClientCollector) -> CollectorState:
        """Push out bundle of completed tasks."""
        try:
            if self.bundle:
                self.queue.completed.put(self.bundle, timeout=DEFAULT_REMOTE_TIMEOUT)
                log.trace(f'Bundle returned ({len(self.tasks)} tasks)')
                if self.keeper is not None:
                    self.keeper.recorded(task.id for task in self.tasks)
                self.tasks.clear()
                self.bundle = None
                self.previous_send = datetime.now()
            else:
                log.trace('Bundle empty')
            return CollectorState.GET_LOCAL
        except QueueFull:
            return CollectorState.PUT_REMOTE

    def finalize(self: ClientCollector) -> CollectorState:
        """Push out any remaining tasks and halt."""
        # Fixed in v2.8.0:
        # Executors may complete without reaching the preferred bundlesize in a client timeout situation.
        # We ensure these get pushed out before shutting down this thread.
        while self.tasks:
            self.pack_bundle()
            self.put_remote()
        log.debug('Done (collector)')
        return CollectorState.HALT


class ClientCollectorThread(Thread):
    """Run client collector within dedicated thread."""

    def __init__(self: ClientCollectorThread, queue: QueueClient, local: Queue[Optional[bytes]],
                 bundlesize: int = DEFAULT_BUNDLESIZE, bundlewait: int = DEFAULT_BUNDLEWAIT,
                 inflight: Optional[TaskCount] = None, keeper: Optional[output_io.SpoolKeeper] = None) -> None:
        """Initialize machine."""
        super().__init__(name='hypershell-client-collector')
        self.machine = ClientCollector(queue=queue, local=local, bundlesize=bundlesize, bundlewait=bundlewait,
                                       inflight=inflight, keeper=keeper)

    def run_with_exceptions(self: ClientCollectorThread) -> None:
        """Run machine."""
        self.machine.run()

    def stop(self: ClientCollectorThread, wait: bool = False, timeout: int = None) -> None:
        """Stop machine."""
        log.warning('Stopping (collector)')
        self.machine.halt()
        super().stop(wait=wait, timeout=timeout)


DEFAULT_SIGNALWAIT: Final[int] = default.task.signalwait
"""Default signal escalation wait period in seconds."""

DEFAULT_TEMPLATE: Final[str] = DEFAULT_TEMPLATE  # redefined for documentation purposes
"""Default command pattern for template expansion."""


def inherited_task_env() -> Dict[str, str]:
    """
    The client's own environment as its tasks inherit it, without the authentication key.

    Every variable that gives a key, in any form the matcher recognises (see
    :func:`~hypershell.core.config.is_key_variable`), is left out, and its name is taken out of
    :const:`OMPI_ENV_LIST`, which is left out too if no other name remains. The client's own
    environment is not modified.
    """
    env = {name: value for name, value in os.environ.items() if not is_key_variable(name)}
    if OMPI_ENV_LIST in env:
        names = [name for name in env.pop(OMPI_ENV_LIST).split(';') if name and not is_key_variable(name)]
        if names:
            env[OMPI_ENV_LIST] = ';'.join(names)
    return env


def task_env(task: Task, slot: int = 0, slot_count: int = 1,
             capture: bool = False, monitor: bool = False) -> Dict[str, str]:
    """
    Build environment dictionary for the given `task` and its executor `slot`.

    The task inherits the client's environment without the authentication key (see
    :func:`inherited_task_env`); the configured task environment (`config.export`) is
    applied over it, so a task is given the key only if that names it explicitly.

    `TASK_OUTPATH` and `TASK_ERRPATH` name the task's sharded spool files when the client
    captures (`capture`), and `TASK_CSVPATH` when it monitors (`monitor`); otherwise each names
    the flat file directly under the spool root, as before 2.10, which the client never writes.
    """
    task_data = task.to_json()
    try:
        # We have to flatten tag data separately, otherwise we'd have TASK_TAG='{...}'
        tag_data = Namespace(task_data.pop('tag')).to_env().flatten(prefix='TASK_TAG')
    except Exception:  # noqa: any exception
        tag_data = {}
    return {
        **inherited_task_env(),
        **load_task_env(),
        **Namespace.from_dict(task_data).to_env().flatten(prefix='TASK'),
        **tag_data,
        'TASK_CWD': config.task.cwd,
        # The task's spool files, sharded by task id, when the client writes them; else the flat paths.
        'TASK_OUTPATH': (output_io.spool_path if capture else output_io.flat_path)(task.id, 'out'),
        'TASK_ERRPATH': (output_io.spool_path if capture else output_io.flat_path)(task.id, 'err'),
        'TASK_CSVPATH': (output_io.spool_path if monitor else output_io.flat_path)(task.id, 'csv'),
        # Zero-based executor slot (0..N-1) and executor count on this client. A task infers a
        # non-colliding resource slice from these (e.g. taskset/OMP/CUDA_VISIBLE_DEVICES).
        'TASK_SLOT': str(slot),
        'TASK_SLOT_COUNT': str(slot_count),
    }


# Captured files pushed to a destination when a task ends: task column and file extension.
CAPTURED_FILES: Final[Tuple[Tuple[str, str], ...]] = (('outpath', 'out'), ('errpath', 'err'), ('csvpath', 'csv'))


# Global CPU count and main memory tracking variables
executor_lock: Lock = Lock()
cores_total: int = CPU_COUNT
cores_active: int = 0
memory_total: int = MEMORY_TOTAL
memory_active: int = 0
tasks_priority: Dict[str, int] = defaultdict(int)
tasks_active: Dict[str, Task] = {}
tasks_pending: Dict[str, Task] = {}

# Tolerances for resource limit exceeded warnings
CPU_TOL: Final[float] = 0.05
MEM_TOL: Final[int] = parse_bytes('5MB')


def backfill_possible(task: Task) -> bool:
    """Check if possible to backfill task before highest priority task start."""

    # This function should never be called directly.
    # It relies on the global lock within acquire_resources()

    # If we are here than the task has either core or memory requirements and is not the highest-priority task.
    # This procedure determines what the worst-case expected start-time of the highest-priority task is
    # given the current running tasks' resources and when they will be reclaimed.
    # If and only if we can account for those resources and the given task has a known walltime time that
    # is less than this expected start-time do we allow it to start (return True).

    if not task.timeout:
        return False  # Cannot backfill if we don't know when the task will end

    max_priority = max(tasks_priority.values())
    priority_task, = islice(filter(lambda t: tasks_priority[t.id] == max_priority, tasks_pending.values()), 1)
    available_cores = cores_total - cores_active
    available_memory = memory_total - memory_active

    # Walk active tasks in order of expected worst-case completion time if known,
    # accumulate cores and memory until we have enough for next highest priority task,
    # if current task can finish in less time than this expected worse-case time, then let it start
    now = datetime.now().astimezone()
    end_times = {t.id: (t.start_time or now) + timedelta(seconds=t.timeout)
                 for t in tasks_active.values() if t.timeout}
    for next_task_id in sorted(end_times.keys(), key=lambda task_id: end_times[task_id]):
        next_task = tasks_active[next_task_id]
        time_remaining = end_times[next_task_id] - now
        available_cores += next_task.cores or 0
        available_memory += next_task.memory or 0
        if (available_cores >= (priority_task.cores or 0) and
            available_memory >= (priority_task.memory or 0) and
            task.timeout < (dt := time_remaining.total_seconds())
        ):
            log.debug(f'Backfilling task ({task.id}): timeout={task.timeout} < {dt:.1f} seconds')
            return True
    else:
        return False


def set_resources(cores: Optional[int] = None, memory: Optional[int] = None) -> None:
    """Set total resources (if we are not using the whole node)."""
    global cores_total, memory_total
    with executor_lock:
        cores_total = cores or CPU_COUNT
        memory_total = memory or MEMORY_TOTAL


def acquire_resources(task: Task) -> Tuple[bool, str, float]:
    """
    Track resources and return (can_start, reason, priority_ratio).
    The priority_ratio is used to compute an adaptive sleep time for waiting tasks.
    We build a range of [0.5, 1.0] seconds to naturally wake up in an orderly fashion.
    """

    global cores_active, memory_active
    with executor_lock:

        # Cores may be unspecified or 0, we bypass this if no resources required
        if task.cores and (available_cores := cores_total - cores_active) < task.cores:
            tasks_priority[task.id] += 1
            tasks_pending[task.id] = task
            max_priority = max(tasks_priority.values())
            return (False,
                    f'cores: {available_cores} < {task.cores}',
                    tasks_priority[task.id] / max_priority)

        # Memory may be unspecified or 0, we bypass this if no resources required
        if task.memory and (available_memory := memory_total - memory_active) < task.memory:
            tasks_priority[task.id] += 1
            tasks_pending[task.id] = task
            max_priority = max(tasks_priority.values())
            return (False,
                    f'memory: {format_bytes(available_memory)} < {format_bytes(task.memory)}',
                    tasks_priority[task.id] / max_priority)

        priority = tasks_priority[task.id]  # Force initialization to 0 if first pass
        max_priority = max(tasks_priority.values())  # Might be the same task

        # If these are the same task we short-circuit the backfill process (priority == max_priority)
        if priority < max_priority and not backfill_possible(task):
            tasks_priority[task.id] += 1
            tasks_pending[task.id] = task
            return (False,
                    f'priority: {priority} < {max_priority}',
                    tasks_priority[task.id] / max_priority)
        else:
            cores_active += task.cores or 0
            memory_active += task.memory or 0
            tasks_priority.pop(task.id, None)
            tasks_pending.pop(task.id, None)
            tasks_active[task.id] = task
            return True, '', 1.0


def release_resources(task: Task) -> None:
    """Release cores and memory."""
    global cores_active, memory_active
    with executor_lock:
        cores_active -= task.cores or 0
        memory_active -= task.memory or 0
        tasks_active.pop(task.id, None)


def insufficient_resources(task: Task) -> Tuple[bool, str]:
    """Signal if and why a client cannot run a task due to insufficient resources."""
    if task.cores and cores_total < task.cores:
        return False, f'cores: {cores_total} < {task.cores}'
    if task.memory and memory_total < task.memory:
        return False, f'memory: {memory_total} < {task.memory}'
    else:
        return True, ''


class TaskState(State, Enum):
    """Finite states for task executor."""
    START = 0
    GET_LOCAL = 1
    CREATE_TASK = 2
    START_TASK = 3
    WAIT_TASK = 4
    CHECK_TASK = 5
    WAIT_SIGNAL = 6
    STOP_TASK = 7
    TERM_TASK = 8
    KILL_TASK = 9
    WAIT_RATE = 10
    PUT_LOCAL = 11
    FINAL = 12
    HALT = 13
    PUT_OUTPUT = 14


# Internal `exit_status` sentinels for tasks that never actually ran.
# NOTE: A task terminated by signal N is recorded with exit_status = -N (subprocess convention),
# so the range -1..-64 can collide with real signal deaths (e.g. SIGHUP=-1, SIGINT=-2, SIGTERM=-15).
# We reserve codes below -1000 for HyperShell-internal conditions to stay clear of that range.
# (The cancel sentinel -1 is an intentional exception - see model.CANCEL_STATUS / SIGHUP cancel.)
# TASK_TEMPLATE_ERROR (-1001, template expansion failed) and TASK_RESOURCE_ERROR (-1002, insufficient
# local resources) are defined in `hypershell.data.model` with NO_RETRY_STATUSES: never retried.


class TaskExecutor(StateMachine):
    """Run tasks locally."""

    id: int
    slot_count: int
    task: Task
    process: Popen
    template: Template
    redirect_output: IO
    redirect_errors: IO
    redirect_monitor: IO | None
    monitor: bool
    capture: bool
    destination_template: Optional[Template]
    destination: Optional[str]
    keeper: Optional[output_io.SpoolKeeper]

    received: datetime
    elapsed: timedelta
    timeout: Optional[int]
    signalwait: int
    ratelimit: Optional[float]
    stop_requested: Optional[datetime]
    attempted_sigint: bool
    attempted_sigterm: bool
    attempted_sigkill: bool
    resource_limit_warned_cores: bool
    resource_limit_warned_memory: bool

    inbound: Queue[Optional[Task]]
    outbound: Queue[Optional[Task]]

    state = TaskState.START
    states = TaskState

    def __init__(self: TaskExecutor,
                 id: int,
                 inbound: Queue[Optional[Task]],
                 outbound: Queue[Optional[Task]],
                 slot_count: int = 1,
                 template: str = DEFAULT_TEMPLATE,
                 redirect_output: IO = None,
                 redirect_errors: IO = None,
                 capture: bool = False,
                 monitor: bool = False,
                 timeout: int = None,
                 signalwait: int = DEFAULT_SIGNALWAIT,
                 ratelimit: float = None,
                 destination: Optional[str] = None,
                 keeper: Optional[output_io.SpoolKeeper] = None) -> None:
        """
        Initialize task executor.

        `destination` is the output destination template, if any; `keeper` is told of each spool
        file stored elsewhere.
        """
        self.id = id
        self.slot_count = slot_count
        self.template = Template(template, shell_env=inherited_task_env)
        self.inbound = inbound
        self.outbound = outbound
        self.redirect_output = redirect_output or sys.stdout
        self.redirect_errors = redirect_errors or sys.stderr
        self.redirect_monitor = None
        self.capture = capture
        self.monitor = monitor
        self.timeout = timeout
        self.signalwait = signalwait
        self.ratelimit = ratelimit
        self.destination_template = None if not destination else Template(destination, shell_env=inherited_task_env)
        self.destination = None
        self.keeper = keeper

    @property
    def slot(self: TaskExecutor) -> int:
        """Zero-based execution slot for this executor (the 1-based `id` re-based to 0)."""
        return self.id - 1

    @functools.cached_property
    def actions(self: TaskExecutor) -> Dict[TaskState, Callable[[], TaskState]]:
        return {
            TaskState.START: self.start,
            TaskState.GET_LOCAL: self.get_local,
            TaskState.CREATE_TASK: self.create_task,
            TaskState.START_TASK: self.start_task,
            TaskState.WAIT_TASK: self.wait_task,
            TaskState.CHECK_TASK: self.check_task,
            TaskState.WAIT_SIGNAL: self.wait_signal,
            TaskState.STOP_TASK: self.stop_task,
            TaskState.TERM_TASK: self.term_task,
            TaskState.KILL_TASK: self.kill_task,
            TaskState.PUT_OUTPUT: self.put_output,
            TaskState.WAIT_RATE: self.wait_ratelimit,
            TaskState.PUT_LOCAL: self.put_local,
            TaskState.FINAL: self.finalize,
        }

    def start(self: TaskExecutor) -> TaskState:
        """Jump to GET_LOCAL state."""
        log.debug(f'Started (executor-{self.id})')
        return TaskState.GET_LOCAL

    def get_local(self: TaskExecutor) -> TaskState:
        """Get the next task from the local queue of new tasks."""
        try:
            self.task = self.inbound.get(timeout=DEFAULT_LOCAL_TIMEOUT)
            self.inbound.task_done()
            self.received = datetime.now()
            return TaskState.CREATE_TASK if self.task else TaskState.FINAL
        except QueueEmpty:
            return TaskState.GET_LOCAL

    def create_task(self: TaskExecutor) -> TaskState:
        """Expand template and initialize task command-line."""
        self.destination = None
        try:
            self.task.client_id = INSTANCE
            self.task.client_host = HOSTNAME
            self.task.command = self.template.expand(
                self.task.args, context={'slot': self.slot, 'slot_count': self.slot_count})
        except Exception as error:
            log.error(f'Template expansion failed for task ({self.task.id}): {error} (task did not run)')
            self.task.start_time = datetime.now().astimezone()
            self.task.completion_time = datetime.now().astimezone()
            self.task.exit_status = TASK_TEMPLATE_ERROR
            return TaskState.PUT_LOCAL
        eligible, reason = insufficient_resources(self.task)
        if not eligible:
            log.error(f'Insufficient resources for task ({self.task.id}): {reason} (task did not run)')
            self.task.start_time = datetime.now().astimezone()
            self.task.completion_time = datetime.now().astimezone()
            self.task.exit_status = TASK_RESOURCE_ERROR
            return TaskState.PUT_LOCAL
        else:
            self.destination = self.expand_destination()
            return TaskState.START_TASK

    def expand_destination(self: TaskExecutor) -> Optional[str]:
        """
        The output destination for the current task, or None to leave its output in the spool.

        The destination template expands against the task arguments, with the task's `id`,
        `attempt`, `group`, `client_host`, `slot` and `slot_count` as named fields. A failed
        expansion, or one that names no registered scheme, is logged and the output stays in the
        spool: the command itself is fine, so the task still runs.
        """
        if self.destination_template is None:
            return None
        context = {'id': self.task.id, 'attempt': self.task.attempt, 'group': self.task.group,
                   'client_host': self.task.client_host, 'slot': self.slot, 'slot_count': self.slot_count}
        try:
            if not (destination := self.destination_template.expand(self.task.args, context=context)):
                raise ValueError('expanded to nothing')
            return output_io.check_template(destination)
        except Exception as error:
            log.error(f'Output destination expansion failed for task ({self.task.id}): {error} '
                      f'(output kept in the spool)')
            return None

    def start_task(self: TaskExecutor) -> TaskState:
        """Start current task locally."""
        resources_available, reason, priority_ratio = acquire_resources(self.task)
        if not resources_available:
            # Adaptive sleep based on priority ratio with added jitter
            # High priority (ratio=1.0) sleeps ~0.5s, low priority (ratio=0.0) sleeps ~1.0s
            base_sleep = 1.0 - 0.5 * priority_ratio  # Linear mapping to [0.5, 1.0]
            jitter = random.uniform(-0.05, 0.05)  # Prevent exact collisions
            sleep_time = max(0.5, min(1.0, base_sleep + jitter))  # Safety clamp
            log.trace(f'Waiting task start ({self.task.id}): {reason} '
                      f'(priority: {priority_ratio:.3f}, waiting: {sleep_time:.3f}s)')
            time.sleep(sleep_time)
            return TaskState.START_TASK
        self.task.start_time = datetime.now().astimezone()  # Possible TZ aware submit_time
        self.task.waited = int((self.task.start_time - self.task.submit_time.astimezone()).total_seconds())
        env = task_env(self.task, self.slot, self.slot_count, capture=self.capture, monitor=self.monitor)
        if self.capture:
            self.task.outpath = env['TASK_OUTPATH']
            self.task.errpath = env['TASK_ERRPATH']
            self.redirect_output = output_io.open_spool(env['TASK_OUTPATH'])
            self.redirect_errors = output_io.open_spool(env['TASK_ERRPATH'])
        if self.monitor:
            self.task.csvpath = env['TASK_CSVPATH']
            self.redirect_monitor = output_io.open_spool(env['TASK_CSVPATH'])
            print('time,cores,memory', file=self.redirect_monitor)
        self.stop_requested = None
        self.attempted_sigint = False
        self.attempted_sigterm = False
        self.attempted_sigkill = False
        self.resource_limit_warned_cores = False
        self.resource_limit_warned_memory = False
        self.process = Popen(self.task.command, shell=True,
                             stdout=self.redirect_output, stderr=self.redirect_errors,
                             cwd=config.task.cwd, env=env)
        log.info(f'Running task ({self.task.id})')
        log.debug(f'Running task ({self.task.id})[{self.process.pid}]: {self.task.command}')
        return TaskState.WAIT_TASK

    def wait_task(self: TaskExecutor) -> TaskState:
        """Wait for current task to complete."""
        try:
            self.task.exit_status = self.process.wait(timeout=DEFAULT_LOCAL_TIMEOUT)
            self.task.completion_time = datetime.now().astimezone()
            elapsed = self.task.completion_time - self.task.start_time
            elapsed_nearest_second = timedelta(seconds=round(elapsed.total_seconds()))
            self.task.duration = int(elapsed.total_seconds())
            log.debug(f'Completed task ({self.task.id}) elapsed: {elapsed_nearest_second}')
            if self.capture:
                self.redirect_output.close()
                self.redirect_errors.close()
            if self.monitor:
                self.redirect_monitor.close()
                clear_processes(self.process.pid)
            release_resources(self.task)
            return TaskState.PUT_OUTPUT if self.destination else TaskState.WAIT_RATE
        except TimeoutExpired:
            self.elapsed = datetime.now().astimezone() - self.task.start_time
            elapsed_nearest_second = timedelta(seconds=round(self.elapsed.total_seconds()))
            if not self.monitor:
                log.trace(f'Waiting task completion ({self.task.id}) elapsed: {elapsed_nearest_second}')
            else:
                ts, cores, memory = check_resources(self.process.pid)
                log.trace(f'Waiting task completion ({self.task.id}) '
                          f'elapsed: {elapsed_nearest_second} '
                          f'cores: {cores:.2f} '
                          f'memory: {format_bytes(memory)}')
                self.task.cores_max = max(self.task.cores_max or 0, cores)
                self.task.memory_max = max(self.task.memory_max or 0, memory)
                print(f'{ts},{cores:.2f},{memory}', file=self.redirect_monitor)
                if (self.task.cores and
                    self.task.cores_max > (self.task.cores + CPU_TOL) and
                    not self.resource_limit_warned_cores
                ):
                    self.resource_limit_warned_cores = True
                    log.warning(f'Resource limit exceeded ({self.task.id}): '
                                f'cores {self.task.cores_max:.2f} (used) > {self.task.cores:.2f} (allocated)')
                if (self.task.memory and
                    self.task.memory_max > (self.task.memory + MEM_TOL) and
                    not self.resource_limit_warned_memory
                ):
                    self.resource_limit_warned_memory = True
                    log.warning(f'Resource limit exceeded ({self.task.id}): memory '
                                f'{format_bytes(self.task.memory_max)} (used) > '
                                f'{format_bytes(self.task.memory)} (allocated)')
            if self.stop_requested:
                return TaskState.WAIT_SIGNAL
            else:
                return TaskState.CHECK_TASK

    def check_task(self: TaskExecutor) -> TaskState:
        """Check for timeout or interrupts."""
        if check_signal() == SIGUSR2:  # NOTE: regardless of CLIENT_STANDALONE_MODE
            log.warning(f'Signal interrupt (SIGUSR2: executor-{self.id})')
            self.stop_requested = datetime.now()
            return TaskState.WAIT_SIGNAL
        timeout = min(filter(None, [self.timeout, self.task.timeout]), default=None)
        if not timeout or self.elapsed.total_seconds() < timeout:
            return TaskState.WAIT_TASK
        else:
            log.warning(f'Walltime limit exceeded ({self.task.id}): {self.elapsed} > {timeout}')
            self.stop_requested = datetime.now()
            return TaskState.WAIT_SIGNAL

    def wait_signal(self: TaskExecutor) -> TaskState:
        """Wait on interrupts."""
        if not self.attempted_sigint:
            return TaskState.STOP_TASK
        elif (datetime.now() - self.stop_requested).total_seconds() < 1 * self.signalwait:
            return TaskState.WAIT_TASK
        elif not self.attempted_sigterm:
            log.error(f'Interrupt ignored ({self.task.id})')
            return TaskState.TERM_TASK
        elif (datetime.now() - self.stop_requested).total_seconds() < 2 * self.signalwait:
            return TaskState.WAIT_TASK
        elif not self.attempted_sigkill:
            log.error(f'Terminate ignored ({self.task.id})')
            return TaskState.KILL_TASK
        elif (datetime.now() - self.stop_requested).total_seconds() < 3 * self.signalwait:
            return TaskState.WAIT_TASK
        else:
            log.critical(f'Process ignored SIGKILL ({self.task.id}: {self.process.pid})')
            log.critical(f'Shutting down executor ({self.id})')
            return TaskState.FINAL

    def stop_task(self: TaskExecutor) -> TaskState:
        """Send SIGINT to task process."""
        log.debug(f'Sending SIGINT ({self.task.id}: {self.process.pid})')
        self.process.send_signal(SIGINT)
        self.attempted_sigint = True
        return TaskState.WAIT_TASK

    def term_task(self: TaskExecutor) -> TaskState:
        """Send SIGTERM to task process."""
        log.debug(f'Sending SIGTERM ({self.task.id}: {self.process.pid})')
        self.process.terminate()
        self.attempted_sigterm = True
        return TaskState.WAIT_TASK

    def kill_task(self: TaskExecutor) -> TaskState:
        """Send SIGKILL or halt executor if ignored."""
        log.debug(f'Sending SIGKILL ({self.task.id}: {self.process.pid})')
        self.process.kill()
        self.attempted_sigkill = True
        return TaskState.WAIT_TASK

    def put_output(self: TaskExecutor) -> TaskState:
        """
        Push the task's spooled files to its destination and record where each one went.

        Each file stored is replaced on the task by its locator. A file that fails to store is
        logged and the task keeps its spool path, so the output is never lost; the exit status is
        never changed, since the task itself ran. The spool file is left in place, and each one
        stored elsewhere is reported to the spool keeper, if any.
        """
        stored = []
        for column, ext in CAPTURED_FILES:
            spool = getattr(self.task, column)
            if not spool:
                continue
            try:
                locator = output_io.put(spool, self.destination, f'{self.task.id}.{ext}')
            except Exception as error:
                cause = str(error).replace('\n', ' ')
                log.error(f'Output push failed for task ({self.task.id}): {self.destination}: '
                          f'{error.__class__.__name__}: {cause} (kept {spool})')
                continue
            setattr(self.task, column, locator)
            log.debug(f'Output pushed for task ({self.task.id}): {locator}')
            if locator != spool:
                stored.append((spool, locator))
        if self.keeper is not None and stored:
            self.keeper.pushed(self.task.id, stored)
        return TaskState.WAIT_RATE

    def wait_ratelimit(self: TaskExecutor) -> TaskState:
        """Ensure the rate limit is not exceeded."""
        if not self.ratelimit:
            return TaskState.PUT_LOCAL
        elapsed = datetime.now() - self.received
        min_seconds = timedelta(seconds=1/self.ratelimit)
        if elapsed > min_seconds:
            return TaskState.PUT_LOCAL
        remaining = (min_seconds - elapsed).total_seconds()
        if remaining <= 1:
            log.trace(f'Rate limit exceeded ({self.task.id}): pausing for {remaining:.2f} seconds')
            time.sleep(remaining)
            return TaskState.PUT_LOCAL
        else:
            log.trace(f'Rate limit exceeded ({self.task.id}): pausing for 1 second ({remaining:.2f} remaining)')
            time.sleep(1)
            return TaskState.WAIT_RATE

    def put_local(self: TaskExecutor) -> TaskState:
        """Put completed task on outbound queue."""
        try:
            self.outbound.put(self.task, timeout=DEFAULT_LOCAL_TIMEOUT)
            return TaskState.GET_LOCAL
        except QueueFull:
            return TaskState.PUT_LOCAL

    def finalize(self: TaskExecutor) -> TaskState:
        """Push out any remaining tasks and halt."""
        log.debug(f'Done (executor-{self.id})')
        if self.redirect_output is not sys.stdout:
            self.redirect_output.close()
        if self.redirect_errors is not sys.stderr:
            self.redirect_errors.close()
        if self.redirect_monitor is not None:
            self.redirect_monitor.close()
        return TaskState.HALT


class TaskThread(Thread):
    """Run task executor within dedicated thread."""

    id: int

    def __init__(self: TaskThread,
                 id: int,
                 inbound: Queue[Optional[str]],
                 outbound: Queue[Optional[str]],
                 slot_count: int = 1,
                 template: str = DEFAULT_TEMPLATE,
                 capture: bool = False,
                 monitor: bool = False,
                 redirect_output: IO = None,
                 redirect_errors: IO = None,
                 timeout: int = None,
                 signalwait: int = DEFAULT_SIGNALWAIT,
                 ratelimit: float = None,
                 destination: Optional[str] = None,
                 keeper: Optional[output_io.SpoolKeeper] = None) -> None:
        """Initialize task executor."""
        self.id = id
        super().__init__(name=f'hypershell-executor-{id}')
        self.machine = TaskExecutor(id=id, inbound=inbound, outbound=outbound, slot_count=slot_count,
                                    template=template,
                                    redirect_output=redirect_output, redirect_errors=redirect_errors,
                                    capture=capture, monitor=monitor, timeout=timeout,
                                    signalwait=signalwait, ratelimit=ratelimit, destination=destination,
                                    keeper=keeper)

    def run_with_exceptions(self: TaskThread) -> None:
        """Run machine."""
        self.machine.run()

    def stop(self: TaskThread, wait: bool = False, timeout: int = None) -> None:
        """Stop machine."""
        log.warning(f'Stopping (executor-{self.id})')
        self.machine.halt()
        super().stop(wait=wait, timeout=timeout)


class HeartbeatState(State, Enum):
    """Finite states for heartbeat machine."""
    START = 0
    SUBMIT = 1
    WAIT = 2
    FINAL = 3
    HALT = 4


DEFAULT_HEARTRATE: Final[int] = default.client.heartrate
"""Period in seconds to wait between heartbeats."""


class ClientHeartbeat(StateMachine):
    """Register heartbeats with remote server."""

    queue: QueueClient
    heartrate: timedelta
    previous: datetime = None

    no_wait: bool = False
    client_state: ClientState = ClientState.RUNNING

    state = HeartbeatState.START
    states = HeartbeatState

    def __init__(self: ClientHeartbeat, queue: QueueClient, heartrate: int = DEFAULT_HEARTRATE) -> None:
        """Initialize heartbeat machine."""
        self.queue = queue
        self.previous = datetime.now()
        self.heartrate = timedelta(seconds=heartrate)

    @functools.cached_property
    def actions(self: ClientHeartbeat) -> Dict[HeartbeatState, Callable[[], HeartbeatState]]:
        return {
            HeartbeatState.START: self.start,
            HeartbeatState.SUBMIT: self.submit,
            HeartbeatState.WAIT: self.wait,
            HeartbeatState.FINAL: self.finalize,
        }

    @staticmethod
    def start() -> HeartbeatState:
        """Jump to SUBMIT state."""
        log.debug(f'Started (heartbeat)')
        return HeartbeatState.SUBMIT

    def submit(self: ClientHeartbeat) -> HeartbeatState:
        """Publish new heartbeat to remote queue."""
        try:
            client_state = self.client_state  # atomic
            heartbeat = Heartbeat.new(state=client_state)
            self.queue.heartbeat.put(heartbeat.pack(), timeout=DEFAULT_REMOTE_TIMEOUT)
            if client_state is ClientState.RUNNING:
                log.trace(f'Heartbeat - running ({heartbeat.host}: {heartbeat.uuid})')
                return HeartbeatState.WAIT
            else:
                log.trace(f'Heartbeat - final ({heartbeat.host}: {heartbeat.uuid})')
                return HeartbeatState.FINAL
        except QueueFull:
            return HeartbeatState.SUBMIT

    def wait(self: ClientHeartbeat) -> HeartbeatState:
        """Wait until next needed heartbeat."""
        if self.no_wait:
            return HeartbeatState.SUBMIT
        now = datetime.now()
        if (now - self.previous) < self.heartrate:
            time.sleep(1)
            return HeartbeatState.WAIT
        else:
            self.previous = now
            return HeartbeatState.SUBMIT

    @staticmethod
    def finalize() -> HeartbeatState:
        """Stop heartbeats."""
        log.debug(f'Done (heartbeat)')
        return HeartbeatState.HALT


class ClientHeartbeatThread(Thread):
    """Run heartbeat machine within dedicated thread."""

    def __init__(self: ClientHeartbeatThread, queue: QueueClient, heartrate: int = DEFAULT_HEARTRATE) -> None:
        """Initialize heartbeat machine."""
        super().__init__(name=f'hypershell-heartbeat')
        self.machine = ClientHeartbeat(queue=queue, heartrate=heartrate)

    def run_with_exceptions(self: ClientHeartbeatThread) -> None:
        """Run machine."""
        self.machine.run()

    def signal_finished(self: ClientHeartbeatThread) -> None:
        """Set client state to communicate completion."""
        self.machine.client_state = ClientState.FINISHED
        self.machine.no_wait = True

    def stop(self: ClientHeartbeatThread, wait: bool = False, timeout: int = None) -> None:
        """Stop machine."""
        log.warning('Stopping (heartbeat)')
        self.machine.halt()
        super().stop(wait=wait, timeout=timeout)


DEFAULT_NUM_THREADS: Final[int] = 1
"""Default number of executor threads per client."""

# Backwards compatibility alias
DEFAULT_NUM_TASKS: Final[int] = DEFAULT_NUM_THREADS

# We do not delay connecting to the server unless explicitly specified
DEFAULT_DELAY: Final[int] = 0
"""Default delay in seconds on client startup."""

DEFAULT_HOST: Final[str] = QueueConfig.host
"""Default host for server connection."""

DEFAULT_PORT: Final[int] = QueueConfig.port
"""Default port for server connection."""

DEFAULT_AUTH: Final[str] = QueueConfig.auth
"""Default authentication key for server (**DO NOT USE THIS**)."""

OMPI_ENV_LIST: Final[str] = 'OMPI_MCA_mca_base_env_list'
"""Open MPI parameter naming the environment variables `mpirun` forwards to remote ranks."""

LAUNCH_ENV_HINT: Final[str] = (f'No key reached this client: {AUTH_ENV} is not set in its environment and '
                               f'no server.auth is configured. A client that \'hs cluster\' starts through a '
                               f'launcher receives its key in {AUTH_ENV}, so the launcher most likely did not '
                               f'pass the environment to the client (e.g., srun --export=NONE).')
"""Likely cause named when a client without a key of its own fails to authenticate."""

LAUNCH_ENV_TLS_HINT: Final[str] = (f'No key reached this client either: {AUTH_ENV} is not set in its environment '
                                   f'and no server.auth is configured. A client that \'hs cluster\' starts '
                                   f'through a launcher receives its key in {AUTH_ENV} and may take its TLS '
                                   f'settings from the '
                                   f'environment too, so the launcher most likely did not pass the environment to '
                                   f'the client (e.g., srun --export=NONE), and the client got neither its key nor '
                                   f'the TLS settings that let it trust the server.')
"""Likely cause named when a client without a key of its own cannot verify the server's certificate."""


class ClientThread(Thread):
    """
    Run client within dedicated thread.
    Run until either disconnect requested from server or `client_timeout` reached.
    Will also halt for SIGUSR2 signal on UNIX.

    Args:
        num_threads (int, optional):
            Number of executor threads (use 0 for auto-detection based on cores).
            See :const:`DEFAULT_NUM_THREADS`.

        bundlesize (int optional):
            Size of task bundles requested from and returned to server. When None (the default),
            no size is advertised, the server uses its own, and finished tasks are returned in
            bundles of :const:`DEFAULT_BUNDLESIZE`.

        bundlewait (int optional):
            Waiting period in seconds before forcing return of task bundle to server.
            See :const:`DEFAULT_BUNDLEWAIT`.

        address (tuple, optional):
            Server host address for server with port number.
            See :const:`DEFAULT_HOST` and :const:`DEFAULT_PORT`.

        auth (str, optional):
            Server authentication key.
            See :const:`DEFAULT_AUTH`.

        template (str, optional):
            Template command pattern. See :const:`DEFAULT_TEMPLATE`.

        redirect_output (IO, optional):
            Optional file-like object for <stdout> redirect.

        redirect_errors (IO, optional):
            Optional file-like object for <stderr> redirect.

        heartrate (int, optional):
            Period in seconds to wait between heartbeats.
            See :const:`DEFAULT_HEARTRATE`,

        capture (bool, optional):
            Isolate task <stdout> and <stderr> in discrete files (default: False).
            With a destination (`output`, else `task.output`), these files (and the `monitor` file) are
            stored there when the task ends, and the task records where they went;
            `task.spool_keep` then sets how many tasks' spool files the client keeps.

        monitor (bool, optional):
            Track CPU cores and memory usage of each task (default: False).

        cores (int, optional):
            Set core limit for client (default: all available cores).

        memory (int, optional):
            Set memory limit for client (default: all available memory).

        delay_start (float, optional):
            Delay in seconds before connecting to server.
            See :const:`DEFAULT_DELAY`.

        no_confirm (bool, optional):
            Disable client confirmation of tasks received.

        client_timeout (int, optional):
            Timeout in seconds before disconnecting from server.
            By default, the client waits for server tor request disconnect.

        task_timeout (int, optional):
            Task-level walltime limit in seconds.
            By default, the client waits indefinitely on tasks.

        task_signalwait (int, optional):
            Signal escalation waiting period in seconds on task timeout.
            See :const:`DEFAULT_SIGNALWAIT`.

        ratelimit (float, optional):
            Maximum allowed tasks per second (default: none).
            There is no limit on task throughput unless specified.

        tls: (TLSConfig, optional):
            TLS configuration for queue interface.
            Clients must connect with compatible configuration.
            See :ref:`security <security>` documentation for details.

        zone (str, optional):
            Name of the zone whose tasks this client runs (default: the default zone).

        output (str, optional):
            Destination template for captured files, in place of `task.output` (which is
            then not read). Used only with `capture` or `monitor`.

    Example:
        >>> from hypershell.client import ClientThread
        >>> client = ClientThread.new(num_threads=16, address=('localhost', 54321),
        ...                           auth='my-secret-key', capture=True)
        >>> client.join()

    See Also:
        - :meth:`run_client`
    """

    client: QueueClient
    num_threads: int
    delay_start: float
    no_confirm: bool

    inbound: Queue[Optional[Task]]
    outbound: Queue[Optional[Task]]
    scheduler: ClientSchedulerThread
    heartbeat: ClientHeartbeatThread
    collector: ClientCollectorThread
    executors: List[TaskThread]
    keeper: Optional[output_io.SpoolKeeper]

    def __init__(self: ClientThread,
                 num_threads: int = DEFAULT_NUM_THREADS,
                 bundlesize: Optional[int] = None,
                 bundlewait: int = DEFAULT_BUNDLEWAIT,
                 address: Tuple[str, int] = (DEFAULT_HOST, DEFAULT_PORT),
                 auth: str = DEFAULT_AUTH,
                 template: str = DEFAULT_TEMPLATE,
                 redirect_output: IO = None,
                 redirect_errors: IO = None,
                 heartrate: int = DEFAULT_HEARTRATE,
                 capture: bool = False,
                 monitor: bool = False,
                 cores: int = None,
                 memory: int = None,
                 delay_start: float = DEFAULT_DELAY,
                 no_confirm: bool = False,
                 client_timeout: int = None,
                 task_timeout: int = None,
                 task_signalwait: int = DEFAULT_SIGNALWAIT,
                 ratelimit: float = None,
                 tls: Optional[TLSConfig] = None,
                 zone: Optional[str] = None,
                 output: Optional[str] = None) -> None:
        """Initialize queue manager and child threads."""
        super().__init__(name='hypershell-client')
        # A destination that cannot be used refuses the client here, before it connects;
        # one given as `output` is used in place of `task.output`, which is then not read.
        if not (capture or monitor):
            destination = None
        elif output is not None:
            destination = output_io.check_template(output)
        else:
            destination = output_io.configured_destination()
        # Spool files are removed only when they are stored elsewhere and a count is set.
        keep = output_io.configured_spool_keep() if destination else None
        self.keeper = None if keep is None else output_io.SpoolKeeper(keep)
        advertised, bundlesize = bundlesize, bundlesize or DEFAULT_BUNDLESIZE
        set_resources(cores, memory)
        if num_threads == 0:
            num_threads = CPU_COUNT
            log.debug(f'Auto-detected {num_threads} executor threads (based on available cores)')
        self.num_threads = num_threads
        self.delay_start = delay_start
        self.no_confirm = no_confirm
        self.client = QueueClient(config=QueueConfig(host=address[0], port=address[1], auth=auth, tls=tls))
        self.inbound = Queue(maxsize=bundlesize)
        self.outbound = Queue(maxsize=bundlesize)
        self.inflight = TaskCount()
        self.scheduler = ClientSchedulerThread(queue=self.client, local=self.inbound,
                                               no_confirm=no_confirm, timeout=client_timeout,
                                               bundlesize=advertised, zone=zone, inflight=self.inflight)
        self.heartbeat = ClientHeartbeatThread(queue=self.client, heartrate=heartrate)
        self.collector = ClientCollectorThread(queue=self.client, local=self.outbound,
                                               bundlesize=bundlesize, bundlewait=bundlewait, inflight=self.inflight,
                                               keeper=self.keeper)
        if ratelimit is not None:
            ratelimit = ratelimit / num_threads
            log.debug(f'Rate limit enabled: {ratelimit:.2} tasks per second per thread')
        self.executors = [TaskThread(id=count+1, slot_count=num_threads,
                                     inbound=self.inbound, outbound=self.outbound,
                                     redirect_output=redirect_output, redirect_errors=redirect_errors,
                                     template=template, capture=capture, monitor=monitor, timeout=task_timeout,
                                     signalwait=task_signalwait, ratelimit=ratelimit, destination=destination,
                                     keeper=self.keeper)
                          for count in range(num_threads)]

    def run_with_exceptions(self: ClientThread) -> None:
        """Start child threads, wait."""
        log.debug(f'Started ({self.num_threads} executors)')
        self.wait_start()
        with self.client:
            self.start_threads()
            self.wait_scheduler()
            self.wait_executors()
            self.wait_collector()
            self.wait_keeper()
            self.wait_heartbeat()
        log.debug('Done')

    def wait_start(self: ClientThread) -> None:
        """Wait constant period or random interval."""
        if self.delay_start == 0:
            return
        if self.delay_start > 0:
            log.debug(f'Waiting ({self.delay_start} seconds)')
            time.sleep(self.delay_start)
        else:
            delay = random.uniform(0, -1 * self.delay_start)
            log.debug(f'Waiting random ({delay:.1f} seconds)')
            time.sleep(delay)

    def start_threads(self: ClientThread) -> None:
        """Start child threads."""
        self.scheduler.start()
        self.collector.start()
        if self.keeper is not None:
            self.keeper.start()
        self.heartbeat.start()
        for executor in self.executors:
            executor.start()

    def wait_scheduler(self: ClientThread) -> None:
        """Wait for all tasks to be completed."""
        log.trace('Waiting (scheduler)')
        self.scheduler.join()

    def wait_collector(self: ClientThread) -> None:
        """Signal collector to halt."""
        log.trace('Waiting (collector)')
        self.outbound.put(None)
        self.collector.join()

    def wait_executors(self: ClientThread) -> None:
        """Send disconnect signal to each task executor thread."""
        for _ in self.executors:
            self.inbound.put(None)  # signal executors to shut down
        for thread in self.executors:
            log.trace(f'Waiting (executor-{thread.id})')
            thread.join()

    def wait_keeper(self: ClientThread) -> None:
        """Let the spool keeper handle the last hand-over, then end it."""
        if self.keeper is not None:
            log.trace('Waiting (spool keeper)')
            self.keeper.finish()
            self.keeper.join()

    def wait_heartbeat(self: ClientThread) -> None:
        """Signal HALT on heartbeat."""
        log.trace('Waiting (heartbeat)')
        self.heartbeat.signal_finished()
        self.heartbeat.join()

    def stop(self: ClientThread, wait: bool = False, timeout: int = None) -> None:
        """Stop child threads before main thread."""
        log.warning('Stopping')
        self.scheduler.stop(wait=wait, timeout=timeout)
        self.collector.stop(wait=wait, timeout=timeout)
        if self.keeper is not None:
            self.keeper.stop(wait=wait, timeout=timeout)
        super().stop(wait=wait, timeout=timeout)


def run_client(num_threads: int = DEFAULT_NUM_THREADS,
               bundlesize: Optional[int] = None,
               bundlewait: int = DEFAULT_BUNDLEWAIT,
               address: Tuple[str, int] = (DEFAULT_HOST, DEFAULT_PORT),
               auth: str = DEFAULT_AUTH,
               template: str = DEFAULT_TEMPLATE,
               redirect_output: IO = None,
               redirect_errors: IO = None,
               capture: bool = False,
               monitor: bool = False,
               cores: int = None,
               memory: int = None,
               heartrate: int = DEFAULT_HEARTRATE,
               delay_start: float = DEFAULT_DELAY,
               no_confirm: bool = False,
               client_timeout: int = None,
               task_timeout: int = None,
               task_signalwait: int = DEFAULT_SIGNALWAIT,
               ratelimit: float = None,
               tls: Optional[TLSConfig] = None,
               zone: Optional[str] = None,
               output: Optional[str] = None) -> None:
    """
    Run client until disconnect signal received or `client_timeout` reached.

    Args:
        num_threads (int, optional):
            Number of executor threads (use 0 for auto-detection based on cores).
            See :const:`DEFAULT_NUM_THREADS`.

        bundlesize (int optional):
            Size of task bundles requested from and returned to server. When None (the default),
            no size is advertised, the server uses its own, and finished tasks are returned in
            bundles of :const:`DEFAULT_BUNDLESIZE`.

        bundlewait (int optional):
            Waiting period in seconds before forcing return of task bundle to server.
            See :const:`DEFAULT_BUNDLEWAIT`.

        address (tuple, optional):
            Server host address for server with port number.
            See :const:`DEFAULT_HOST` and :const:`DEFAULT_PORT`.

        auth (str, optional):
            Server authentication key.
            See :const:`DEFAULT_AUTH`.

        template (str, optional):
            Template command pattern. See :const:`DEFAULT_TEMPLATE`.

        redirect_output (IO, optional):
            Optional file-like object for <stdout> redirect.

        redirect_errors (IO, optional):
            Optional file-like object for <stderr> redirect.

        heartrate (int, optional):
            Period in seconds to wait between heartbeats.
            See :const:`DEFAULT_HEARTRATE`,

        capture (bool, optional):
            Isolate task <stdout> and <stderr> in discrete files (default: False).
            With a destination (`output`, else `task.output`), these files (and the `monitor` file) are
            stored there when the task ends, and the task records where they went;
            `task.spool_keep` then sets how many tasks' spool files the client keeps.

        monitor (bool, optional):
            Track CPU cores and memory usage of each task (default: False).

        cores (int, optional):
            Set core limit for client (default: all available cores).

        memory (int, optional):
            Set memory limit for client (default: all available memory).

        delay_start (float, optional):
            Delay in seconds before connecting to server.
            See :const:`DEFAULT_DELAY`.

        no_confirm (bool, optional):
            Disable client confirmation of tasks received.

        client_timeout (int, optional):
            Timeout in seconds before disconnecting from server.
            By default, the client waits for server tor request disconnect.

        task_timeout (int, optional):
            Task-level walltime limit in seconds.
            By default, the client waits indefinitely on tasks.

        task_signalwait (int, optional):
            Signal escalation waiting period in seconds on task timeout.
            See :const:`DEFAULT_SIGNALWAIT`.

        ratelimit (float, optional):
            Maximum allowed tasks per second (default: none).
            There is no limit on task throughput unless specified.

        tls: (TLSConfig, optional):
            TLS configuration for queue interface.
            Clients must connect with compatible configuration.
            See :ref:`security <security>` documentation for details.

        zone (str, optional):
            Name of the zone whose tasks this client runs (default: the default zone).

        output (str, optional):
            Destination template for captured files, in place of `task.output` (which is
            then not read). Used only with `capture` or `monitor`.

    Example:
        >>> from hypershell.client import run_client
        >>> run_client(num_threads=16, address=('localhost', 54321),
        ...            auth='my-secret-key', capture=True)

    See Also:
        - :meth:`ClientThread`
    """
    thread = ClientThread.new(num_threads=num_threads,
                              bundlesize=bundlesize,
                              bundlewait=bundlewait,
                              address=address,
                              auth=auth,
                              template=template,
                              capture=capture,
                              monitor=monitor,
                              cores=cores,
                              memory=memory,
                              redirect_output=redirect_output,
                              redirect_errors=redirect_errors,
                              heartrate=heartrate,
                              delay_start=delay_start,
                              no_confirm=no_confirm,
                              client_timeout=client_timeout,
                              task_timeout=task_timeout,
                              task_signalwait=task_signalwait,
                              ratelimit=ratelimit,
                              tls=tls,
                              zone=zone,
                              output=output)
    try:
        join_waking(thread)
    except Exception:
        thread.stop()
        raise


APP_NAME = 'hs client'
APP_USAGE = f"""\
Usage:
  hs client [-h] [-H ADDR] [-p PORT] [-N THREADS] [-C CORES] [-M MEMORY]   
            [--template CMD] [-d DELAY] [-T TIMEOUT] [-W TIMEOUT] [-b SIZE] [-S WAIT] [-w WAIT]
            [--capture [-o DEST] | [-o PATH] [-e PATH]] [--no-confirm] [--monitor] [--zone NAME]
            [--no-tls | [--tls-ca PATH] [--tls-cert PATH] [--tls-key PATH]]

  Launch client directly, run tasks in parallel.\
"""

APP_HELP = f"""\
{APP_USAGE}

  Tasks are pulled from server in bundles and run locally within the client environment. 
  By default the bundle size is one, meaning that at small scales there is greater responsiveness. 
  It is recommended to coordinate these parameters with the server.
  
  By default the client uses all available cores and memory on the server.
  More than one client can run per server by limiting resources allocated to them.
  The number of executor threads (-N) represents parallel execution slots.
  Use -N0 for auto-detection (sets threads equal to available cores).
  With resource management, actual parallelism depends on task requirements.

  The key to connect to the server is taken from the {AUTH_ENV} environment
  variable or from server.auth in a configuration file, never from the command line.
  
Options:
  -N, --num-threads   NUM   Number executor threads, 0=auto (default: {DEFAULT_NUM_THREADS}).
  -t, --template      CMD   Command-line template pattern (default: "{DEFAULT_TEMPLATE}").
  -b, --bundlesize    SIZE  Bundle size to request and return (default: client.bundlesize or
                            HYPERSHELL_CLIENT_BUNDLESIZE when set, else server's).
  -w, --bundlewait    SEC   Wait before flushing tasks, none once idle; seconds, 30s, 5m or [D-]HH:MM:SS (default: client.bundlewait, {DEFAULT_BUNDLEWAIT}).
      --zone          NAME  Run only tasks of this zone (default: tasks without a zone).
  -H, --host          ADDR  Hostname for server (default: server.host, else server.advertise,
                            else server.bind if one address, else localhost).
  -p, --port          NUM   Port number for server (default: {DEFAULT_PORT}).
      --no-tls              Disable TLS for queue interface (not recommended).
      --tls-key             Path to TLS private key file (default: <auto>).
      --tls-cert            Path to TLS certificate file (default: <auto>).
      --tls-ca              Path to TLS CA certificate file (default: <auto>).
  -d, --delay-start   SEC   Start-up delay; seconds, 30s, 1h30m or [D-]HH:MM:SS; --delay-start=-10m is random up to 10m (default: {DEFAULT_DELAY}).
      --no-confirm          Disable confirmation of task bundle received.
  -o, --output        PATH  Redirect task output (default: <stdout>); with --capture,
                            destination for captured files (default: task.output).
  -e, --errors        PATH  Redirect task errors (default: <stderr>).
      --capture             Capture individual task <stdout> and <stderr> (default: when task.output is set).
      --monitor             Capture cores and memory used by tasks.
  -C, --client-cores  NUM   Limit available cores for client (default: all cores).
  -M, --client-memory MEM   Memory limit for client; K/M/G/T[B|iB] are powers of 1024 (default: all memory).
  -T, --timeout       SEC   Shutdown if no tasks received; seconds, 1h30m, 1.5h or [D-]HH:MM:SS (default: never).
  -W, --task-timeout  SEC   Task-level walltime limit; seconds, 1h30m, 1.5h or [D-]HH:MM:SS (default: none).
  -R, --ratelimit     NUM   Maximum allowed tasks per second; a number, e.g. 0.5 (default: none).
  -S, --signalwait    SEC   Task-level signal escalation wait period; seconds, 30s, 5m or [D-]HH:MM:SS (default: {DEFAULT_SIGNALWAIT}).
  -h, --help                Show this message and exit.\
"""


class ClientApp(ReadingMixin, Application):
    """Run individual client directly."""

    name = APP_NAME
    interface = Interface(APP_NAME, APP_USAGE, APP_HELP)

    num_threads: int = DEFAULT_NUM_THREADS
    ranged(interface, '-N', '--num-threads', '--num-tasks', setting='relay.num_threads', hidden=('--num-tasks', ),
           default=num_threads, dest='num_threads')
    # NOTE: --num-tasks maintained for backwards compatibility

    host: Optional[str] = None  # By client_host when not given (see check_args)
    interface.add_argument('-H', '--host', default=host)

    port: int = config.server.port
    ranged(interface, '-p', '--port', setting='server.port', default=port)

    auth: Optional[str] = None  # The key is resolve_auth('server') (see run)
    refuse_key_option(interface)

    template: str = DEFAULT_TEMPLATE
    interface.add_argument('-t', '--template', default=template)

    bundlesize: Optional[int] = None  # Advertised only when given (see advertised_size)
    ranged(interface, '-b', '--bundlesize', setting='client.bundlesize', default=bundlesize)

    bundlewait: int = config.client.bundlewait
    ranged(interface, '-w', '--bundlewait', setting='client.bundlewait', default=bundlewait)

    delay_start: float = DEFAULT_DELAY
    ranged(interface, '-d', '--delay-start', setting='option.delay', default=delay_start)

    zone: Optional[str] = None
    interface.add_argument('--zone', default=None)

    task_timeout: Optional[int] = config.task.timeout or None
    client_timeout: Optional[int] = config.client.timeout or None
    ratelimit: Optional[float] = config.client.ratelimit or None
    ranged(interface, '-T', '--timeout', setting='option.client.timeout', default=client_timeout, dest='client_timeout')
    ranged(interface, '-W', '--task-timeout', setting='option.client.task_timeout', default=task_timeout,
           dest='task_timeout')
    ranged(interface, '-R', '--ratelimit', setting='client.ratelimit', default=ratelimit)

    task_signalwait: int = config.task.signalwait
    ranged(interface, '-S', '--signalwait', setting='task.signalwait', default=task_signalwait, dest='task_signalwait')

    no_confirm: bool = False
    interface.add_argument('--no-confirm', action='store_true')

    output_path: str = None
    errors_path: str = None
    interface.add_argument('-o', '--output', default=None, dest='output_path')
    interface.add_argument('-e', '--errors', default=None, dest='errors_path')

    capture: bool = False
    monitor: bool = False
    interface.add_argument('--capture', action='store_true')
    interface.add_argument('--monitor', action='store_true')

    # The destination for captured files: -o/--output given with --capture, else `task.output`, which turns
    # capture on unless -o or -e is given without --capture (checked with the arguments).
    output: Optional[str] = None

    client_cores: Optional[int] = config.client.cores or None
    client_memory: Optional[int] = config.client.memory or None
    ranged(interface, '-C', '--client-cores', setting='client.cores', default=client_cores, dest='client_cores')
    ranged(interface, '-M', '--client-memory', setting='client.memory', default=client_memory, dest='client_memory')

    tls: Optional[TLSConfig] = None
    tls_enabled: bool = True
    tls_cert: str = config.server.tls.cert
    tls_key: str = config.server.tls.key
    tls_ca: str = config.server.tls.cafile
    interface.add_argument('--no-tls', action='store_false', dest='tls_enabled')
    interface.add_argument('--tls-key', default=tls_key)
    interface.add_argument('--tls-cert', default=tls_cert)
    interface.add_argument('--tls-ca', default=tls_ca)

    # Hidden options used as helpers for shell completion
    interface.add_argument('--available-cores', action='version', version=str(cpu_count()))
    interface.add_argument('--available-ssh-groups', action='version', version='\n'.join(SSH_GROUPS))

    # Seconds from `client.heartrate` (any duration form), read when the arguments are checked.
    heartrate: int | float = DEFAULT_HEARTRATE

    exceptions = {
        EOFError: functools.partial(handle_disconnect, logger=log),
        ConnectionResetError: functools.partial(handle_disconnect, logger=log),
        ConnectionRefusedError: functools.partial(handle_exception, logger=log, status=exit_status.runtime_error),
        AuthenticationError: functools.partial(handle_exception, logger=log, status=exit_status.runtime_error),
        HostAddressInfo: functools.partial(handle_address_unknown, logger=log, status=exit_status.runtime_error),
        **get_shared_exception_mapping(__name__),
    }

    def run(self: ClientApp) -> None:
        """Run client."""
        self.auth = resolve_auth('server')
        # The hints below name a missing key only when none came from the environment or a configuration file.
        no_key = (not any(is_key_variable(name, sections=(('server', ), )) for name in os.environ)
                  and self.auth == DEFAULT_AUTH)
        try:
            with reading('configuration'):
                self.check_args()
            self.enable_tls()
            run_client(num_threads=self.num_threads,
                       bundlesize=advertised_size(self.bundlesize),
                       bundlewait=self.bundlewait,
                       address=(self.host, self.port),
                       auth=self.auth,
                       template=self.template,
                       redirect_output=self.output_stream,
                       redirect_errors=self.errors_stream,
                       capture=self.capture,
                       monitor=self.monitor,
                       cores=self.client_cores,
                       memory=self.client_memory,
                       delay_start=self.delay_start,
                       no_confirm=self.no_confirm,
                       heartrate=self.heartrate,
                       client_timeout=self.client_timeout,
                       task_timeout=self.task_timeout,
                       task_signalwait=self.task_signalwait,
                       ratelimit=self.ratelimit,
                       tls=self.tls,
                       zone=self.zone,
                       output=self.output)
        except gaierror:
            raise HostAddressInfo(f'Could not resolve host \'{self.host}\'')
        except AuthenticationError as error:
            if no_key:
                raise AuthenticationError(f'{error}\n{LAUNCH_ENV_HINT}') from error
            raise
        except ssl.SSLCertVerificationError as error:
            if no_key:
                raise ssl.SSLCertVerificationError(error.errno, f'{error}\n{LAUNCH_ENV_TLS_HINT}') from error
            raise

    def check_args(self: ClientApp) -> None:
        """Check for logical errors in command-line arguments."""
        if self.capture and self.errors_path:
            raise ArgumentError('Cannot specify --capture with --errors')
        # A destination from `task.output` turns capture on, unless -o or -e asks for the merged streams.
        merged = bool(self.output_path or self.errors_path) and not self.capture
        if self.capture and self.output_path is not None:
            self.output = output_io.option_destination(self.output_path)
        elif not merged:
            self.output = output_io.configured_destination()
            if self.output is not None:
                self.capture = True
        if self.zone is not None:
            try:
                self.zone = zone_name(self.zone)
            except ValueError as error:
                raise ArgumentError(str(error)) from error
        self.heartrate = config_seconds('client', 'heartrate')
        if self.host is None:
            self.host = client_host()
        if self.auth == DEFAULT_AUTH:
            log.warning('Using default authentication key - do not use this in production!')
        if not self.tls_enabled:
            log.warning('TLS is disabled - this is not recommended for production!')

    def enable_tls(self: ClientApp) -> None:
        """Configure TLS if enabled."""
        if self.tls_enabled:
            self.tls = tls_from_namespace({
                **config.server.tls,
                'cert': self.tls_cert,
                'key': self.tls_key,
                'cafile': self.tls_ca,
            })

    @functools.cached_property
    def output_stream(self: ClientApp) -> IO:
        """IO stream for task outputs (with --capture, -o names a destination, not this stream)."""
        return sys.stdout if (not self.output_path or self.capture) else open(self.output_path, mode='w')

    @functools.cached_property
    def errors_stream(self: ClientApp) -> IO:
        """IO stream for task errors."""
        return sys.stderr if not self.errors_path else open(self.errors_path, mode='w')

    def __exit__(self: ClientApp,
                 exc_type: Optional[Type[Exception]],
                 exc_val: Optional[Exception],
                 exc_tb: Optional[TracebackType]) -> None:
        """Close IO streams if necessary."""
        if self.output_stream is not sys.stdout:
            self.output_stream.close()
        if self.errors_stream is not sys.stderr:
            self.errors_stream.close()
