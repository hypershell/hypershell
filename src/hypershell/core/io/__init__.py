# SPDX-FileCopyrightText: 2026 Geoffrey Lentner
# SPDX-License-Identifier: Apache-2.0

"""
Captured task output: where it is spooled, where it is stored, and how it is read back.

A client spools each task's captured files locally (:func:`spool_path`, :func:`open_spool`), then
puts them at a destination and records the locator it gets back on the task row. Every reader opens
that locator through :func:`open`, whatever the scheme. A :class:`SpoolKeeper` removes spool files
whose stored copies are recorded, as `task.spool_keep` allows. A destination or locator names its scheme
as a URL does (``s3://bucket/prefix``); a value without one is a path, read as ``file://``.

Schemes register a :class:`Destination` backend (:func:`register`): ``file`` (local and shared
filesystems, SFTP for reading from another host) and ``s3`` (S3 and S3-compatible stores, the "s3"
extra). A backend loads its own dependencies only when used.
"""


# Type annotations
from __future__ import annotations
from typing import Any, BinaryIO, Dict, Final, IO, Iterable, List, Optional, Tuple

# Standard libs
import os
import re
import builtins
from abc import ABC, abstractmethod
from collections import deque
from queue import Queue, Empty as QueueEmpty

# External libs
from cmdkit.config import Configuration, ConfigurationError
from cmdkit.cli import ArgumentError

# Internal libs
from hypershell.core.platform import default_path
from hypershell.core.config import config, blame, PARAM_UNSET
from hypershell.core.thread import Thread
from hypershell.core.logging import Logger

# Public interface
__all__ = ['Destination', 'UnknownScheme', 'register', 'scheme_of', 'backend_for', 'schemes',
           'put', 'open', 'exists', 'delete', 'check_template', 'configured_destination', 'option_destination',
           'shard', 'spool_root', 'spool_path', 'flat_path', 'open_spool', 'SHARD_WIDTH',
           'SpoolKeeper', 'configured_spool_keep']

# Initialize logger
log = Logger.with_name(__name__)


SHARD_WIDTH: Final[int] = 2
"""Hex digits of the task id per shard level (two levels of 256 directories)."""

SCHEME_PATTERN: Final[re.Pattern] = re.compile(r'^([A-Za-z][A-Za-z0-9+.-]*)://')
"""A value naming its scheme, as a URL does."""


class UnknownScheme(RuntimeError):
    """A destination or locator names a scheme with no registered backend."""


class Destination(ABC):
    """
    A place captured output is stored and read back from.

    A backend stores a spooled file under an expanded destination and returns a locator, a text
    that names the stored copy alone and is recorded on the task row; every other method takes a
    locator.
    """

    scheme: str

    @abstractmethod
    def put(self: Destination, path: str, destination: str, name: str) -> str:
        """Store the local file `path` as `name` under `destination`; return its locator."""

    @abstractmethod
    def open(self: Destination, locator: str, host: Optional[str] = None) -> BinaryIO:
        """
        A readable binary stream of the stored file at `locator`.

        `host` is the task's client host, which a backend may need to find a file it names.
        """

    @abstractmethod
    def exists(self: Destination, locator: str) -> bool:
        """True when the stored file at `locator` exists."""

    @abstractmethod
    def delete(self: Destination, locator: str) -> None:
        """Remove the stored file at `locator`; a file already gone is not an error."""

    def check(self: Destination, template: str) -> None:
        """Refuse a destination template this backend cannot use (raise ValueError or RuntimeError)."""


REGISTRY: Dict[str, Destination] = {}
"""Backends by scheme name (lower case)."""


def register(scheme: str, backend: Destination) -> None:
    """Make `backend` the one that stores and reads `scheme`."""
    REGISTRY[scheme.lower()] = backend


def schemes() -> Tuple[str, ...]:
    """The registered scheme names."""
    return tuple(REGISTRY)


def scheme_of(value: str) -> str:
    """
    The scheme `value` names, in lower case.

    A value that does not begin with ``<scheme>://`` is a path, which is ``file``.
    """
    match = SCHEME_PATTERN.match(value)
    return 'file' if match is None else match.group(1).lower()


def backend_for(value: str) -> Destination:
    """The backend for `value`'s scheme; :class:`UnknownScheme` when none is registered."""
    scheme = scheme_of(value)
    try:
        return REGISTRY[scheme]
    except KeyError:
        raise UnknownScheme(f'No backend for scheme "{scheme}://" ({value})') from None


def put(path: str, destination: str, name: str) -> str:
    """Store the local file `path` as `name` under `destination`; return its locator."""
    return backend_for(destination).put(path, destination, name)


def open(locator: str, host: Optional[str] = None) -> BinaryIO:  # noqa: shadows builtin on purpose
    """A readable binary stream of the stored file at `locator` (`host`: the task's client host)."""
    return backend_for(locator).open(locator, host=host)


def exists(locator: str) -> bool:
    """True when the stored file at `locator` exists."""
    return backend_for(locator).exists(locator)


def delete(locator: str) -> None:
    """Remove the stored file at `locator`."""
    backend_for(locator).delete(locator)


def check_template(template: Optional[str]) -> Optional[str]:
    """
    The destination `template` when a backend can use it, else raise.

    Empty or None is no destination (None). A template must begin with a registered scheme or
    ``/``; its backend then checks the rest. Raises :class:`UnknownScheme`, ValueError or the
    backend's own RuntimeError.
    """
    if not template:
        return None
    if not template.startswith('/') and SCHEME_PATTERN.match(template) is None:
        raise ValueError(f'Destination must begin with a scheme ({", ".join(f"{s}://" for s in schemes())}) '
                         f'or "/": {template!r}')
    backend_for(template).check(template)
    return template


def configured_destination(base: Optional[Configuration] = None) -> Optional[str]:
    """
    The `task.output` destination template, checked (None when it is unset or empty).

    A template that names no registered scheme, or that its backend refuses, raises
    `ConfigurationError` naming where the value came from, so a command stops before it starts
    (exit status 3). A backend's own RuntimeError (a missing optional dependency) is raised as it is.
    """
    base = config if base is None else base
    value, form = _task_setting(base, 'output')
    if value is None or value == '' or value == PARAM_UNSET:
        return None
    try:
        return check_template(str(value))
    except (ValueError, UnknownScheme) as error:
        source = blame(base, 'task', form)
        origin = f' ({source})' if source else ''
        raise ConfigurationError(f'Bad task.output destination{origin}: {error}') from error


def option_destination(value: Optional[str], option: str = '-o/--output') -> str:
    """
    The destination template given on the command line by `option`, checked.

    A value given with ``--capture`` names the destination in place of `task.output`, which is then
    not read. An empty value, or one no backend can use, raises `ArgumentError` naming the option, so
    the command stops before it starts. A backend's own RuntimeError (a missing optional dependency)
    is raised as it is.
    """
    if not value or not value.strip():
        raise ArgumentError(f'Expected a destination for {option} with --capture (given an empty value)')
    try:
        return check_template(value)
    except (ValueError, UnknownScheme) as error:
        raise ArgumentError(f'Bad {option} destination: {error}') from error


def _task_setting(base: Configuration, name: str) -> Tuple[Any, Optional[str]]:
    """
    The value of `task.<name>` in `base` and the form that gives it (`name`, `name_env` or `name_eval`).

    The key is read by attribute, so its `_env` and `_eval` forms resolve as for any setting. Neither
    form given is (None, None). A variable that is not set, or a command that fails, raises
    `ConfigurationError` naming the key and where it came from. Only the error's type is named, as
    its text can carry a command's output; more than one form given in one place is named as
    `cmdkit` names it, since that text carries none.
    """
    table = base.get('task', None)
    if not isinstance(table, dict):
        return None, None
    form = next((given for given in (name, f'{name}_env', f'{name}_eval') if given in table), None)
    if form is None:
        return None, None
    try:
        value = getattr(table, name)
    except AttributeError as error:
        raise ConfigurationError(f'task.{name} could not be resolved: {error} '
                                 f'({blame(base, "task", form)})') from None
    except Exception as error:
        raise ConfigurationError(f'task.{name} could not be resolved: {type(error).__name__} '
                                 f'({blame(base, "task", form)})') from None
    if value is None and form == f'{name}_env':
        raise ConfigurationError(f'task.{form} names {table[form]}, which is not set ({blame(base, "task", form)})')
    return value, form


def shard(task_id: str) -> Tuple[str, str]:
    """
    The two shard directories for `task_id`, from its trailing hex digits.

    The trailing digits are random in every task id (a time-ordered id begins with its timestamp),
    so tasks spread evenly: no directory above the files holds more than 256 entries.
    """
    tail = task_id[-2 * SHARD_WIDTH:]
    return tail[:SHARD_WIDTH], tail[SHARD_WIDTH:]


def spool_root() -> str:
    """The local directory a client spools captured output under (``<lib>/task``)."""
    return os.path.join(default_path.lib, 'task')


def spool_path(task_id: str, ext: str, root: Optional[str] = None) -> str:
    """The local spool file for `task_id` with extension `ext`, sharded under `root` (default: the spool root)."""
    return os.path.join(root or spool_root(), *shard(task_id), f'{task_id}.{ext}')


def flat_path(task_id: str, ext: str, root: Optional[str] = None) -> str:
    """The unsharded file for `task_id` with extension `ext` directly under `root` (default: the spool root), as before 2.10."""
    return os.path.join(root or spool_root(), f'{task_id}.{ext}')


def open_spool(path: str, mode: str = 'w') -> IO:
    """Open the spool file at `path` for writing, making its directories as needed."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    return builtins.open(path, mode=mode)


def configured_spool_keep(base: Optional[Configuration] = None) -> Optional[int]:
    """
    The `task.spool_keep` count (None when it is unset: every spool file is kept).

    The key is read by attribute, so its `_env` and `_eval` forms resolve; the loaded configuration
    holds the value checked against its range.
    """
    base = config if base is None else base
    value, _ = _task_setting(base, 'spool_keep')
    if value is None or value == '' or value == PARAM_UNSET:
        return None
    return int(value)


# A spooled file and the locator of its stored copy.
SpoolPair = Tuple[str, str]


class SpoolKeeper(Thread):
    """
    Remove a client's spool files once their stored copies are recorded, keeping the newest `keep` tasks'.

    The executors report each file stored somewhere other than its spool (:meth:`pushed`), and the
    collector reports the tasks whose results it has handed to the server (:meth:`recorded`). A
    recorded task's spool files join the kept ones; past the newest `keep` tasks, the oldest are
    removed, each only when its stored copy exists at that moment. A file whose copy cannot be
    confirmed is left in place, so the spool never loses the only full copy. Files the client still
    keeps when it exits stay. :meth:`finish` drains what was reported and ends the thread.
    """

    keep: int
    reports: Queue[Optional[Tuple[str, object]]]
    pending: Dict[str, List[SpoolPair]]
    kept: deque[List[SpoolPair]]
    removed: int
    halted: bool

    def __init__(self: SpoolKeeper, keep: int) -> None:
        """Keep the newest `keep` recorded tasks' spool files (0: remove each once recorded)."""
        super().__init__(name='hypershell-spool-keeper')
        if keep < 0:
            raise ValueError(f'Spool keep count must not be negative ({keep})')
        self.keep = keep
        self.reports = Queue()
        self.pending = {}
        self.kept = deque()
        self.removed = 0
        self.halted = False

    def pushed(self: SpoolKeeper, task_id: str, pairs: Iterable[SpoolPair]) -> None:
        """Report the task's spool files that were stored elsewhere, each with its copy's locator."""
        pairs = [(spool, locator) for spool, locator in pairs if spool != locator]
        if pairs:
            self.reports.put(('pushed', (task_id, pairs)))

    def recorded(self: SpoolKeeper, task_ids: Iterable[str]) -> None:
        """Report tasks whose results, with the locators, were handed to the server."""
        self.reports.put(('recorded', list(task_ids)))

    def finish(self: SpoolKeeper) -> None:
        """End the thread once every report so far is handled."""
        self.reports.put(None)

    def run_with_exceptions(self: SpoolKeeper) -> None:
        """Handle reports until finished or halted."""
        from hypershell.core.queue import DEFAULT_LOCAL_TIMEOUT  # Loaded with the client already
        log.debug(f'Started (spool keeper: keep {self.keep})')
        while not self.halted:
            try:
                report = self.reports.get(timeout=DEFAULT_LOCAL_TIMEOUT)
            except QueueEmpty:
                continue
            if report is None:
                break
            kind, data = report
            if kind == 'pushed':
                task_id, pairs = data
                self.pending[task_id] = pairs
            else:
                self.handle_recorded(data)
        log.debug(f'Done (spool keeper: removed {self.removed} files, kept {sum(map(len, self.kept))})')

    def handle_recorded(self: SpoolKeeper, task_ids: List[str]) -> None:
        """Keep the recorded tasks' pushed files, then remove the oldest past the count."""
        for task_id in task_ids:
            pairs = self.pending.pop(task_id, None)
            if pairs:
                self.kept.append(pairs)
        while len(self.kept) > self.keep and not self.halted:
            for spool, locator in self.kept.popleft():
                self.remove(spool, locator)

    def remove(self: SpoolKeeper, spool: str, locator: str) -> None:
        """Remove the spool file when its stored copy exists; otherwise leave it."""
        try:
            if not exists(locator):
                log.warning(f'Spool file kept: no stored copy at {locator} ({spool})')
                return
            delete(spool)
            self.removed += 1
            log.trace(f'Spool file removed: {spool} (stored at {locator})')
        except Exception as error:
            cause = str(error).replace('\n', ' ')
            log.warning(f'Spool file kept: {error.__class__.__name__}: {cause} ({spool})')

    def stop(self: SpoolKeeper, wait: bool = False, timeout: Optional[int] = None) -> None:
        """Halt at once, leaving any spool file not yet handled."""
        log.warning('Stopping (spool keeper)')
        self.halted = True
        super().stop(wait=wait, timeout=timeout)


# Backends registered at import (each loads its own dependencies only when used).
from hypershell.core.io.file import FileDestination  # noqa: E402 (needs the definitions above)
from hypershell.core.io.s3 import S3Destination  # noqa: E402 (boto3 is imported only on use)
register('file', FileDestination())
register('s3', S3Destination())
