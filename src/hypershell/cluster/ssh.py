# SPDX-FileCopyrightText: 2026 Geoffrey Lentner
# SPDX-License-Identifier: Apache-2.0

"""SSH-based cluster implementation."""


# Type annotations
from __future__ import annotations
from typing import Type, List, Iterable, Tuple, IO, Final, Optional

# Standard libs
import re
import sys
import shlex
import secrets
from subprocess import Popen

# External libs
from cmdkit.config import ConfigurationError, Namespace

# Internal libs
from hypershell.core.tls import TLSConfig
from hypershell.core.config import config, blame
from hypershell.core.thread import Thread, join_waking
from hypershell.core.logging import Logger
from hypershell.core.template import DEFAULT_TEMPLATE
from hypershell.client import DEFAULT_DELAY, DEFAULT_SIGNALWAIT
from hypershell.submit import DEFAULT_BUNDLEWAIT
from hypershell.server import (ServerThread, DEFAULT_PORT, DEFAULT_BUNDLESIZE, DEFAULT_SERVER_POLL,
                               DEFAULT_EVICT)
from hypershell.cluster.launch import ClientLaunch, advertised_host, client_launch, ssh_env_exports, ssh_launch_args
from hypershell.cluster.watch import watch_launched

# Public interface
__all__ = ['run_ssh', 'SSHCluster', 'NodeList', 'DEFAULT_REMOTE_EXE']

# Initialize logger
log = Logger.with_name('hypershell.cluster')


DEFAULT_REMOTE_EXE: Final[str] = 'hs'
"""Default program remote clients are launched as (the `hs` on their `PATH`).

.. versionchanged:: 2.9.0
   ``hs``; formerly ``hyper-shell``.
"""


def run_ssh(*args, **kwargs) -> None:
    """
    Run cluster with remote clients via SSH until completion.

    All function arguments are forwarded directly into the
    :class:`~hypershell.cluster.ssh.SSHCluster` thread.

    Example:
        >>> from hypershell.cluster import run_ssh
        >>> run_ssh(
        ...     nodelist=['a00.cluster', 'a01.cluster', 'a02.cluster'],
        ...     restart_mode=True, max_retries=2, eager=True,
        ...     client_timeout=600, task_timeout=300, capture=True
        ... )

    See Also:
        - :class:`~hypershell.cluster.ssh.SSHCluster`
    """
    thread = SSHCluster.new(*args, **kwargs)
    try:
        join_waking(thread)
    except Exception:
        thread.stop()
        raise


class SSHCluster(Thread):
    """
    Run server with individual external ssh clients.

    Every host's `ssh` is watched while the server runs (see :func:`~hypershell.cluster.watch.watch_launched`):
    a non-zero exit is warned about, naming the host, while the others still run, and if every host's
    has exited, leaving the server with work it would otherwise wait on forever, the server is stopped
    and :class:`~hypershell.cluster.watch.ClusterLaunchError` is raised.

    Args:
        source (Iterable[str], optional):
            Any iterable of command-line tasks.
            A new `source` results in a :class:`~hypershell.submit.SubmitThread` populating
            either the database or the queue directly depending on `in_memory`.

        nodelist (List[str], required):
            List of hostnames for launching clients.
            See also: :class:`~hypershell.cluster.ssh.NodeList`.

        num_threads (int, optional):
            Number of executor threads (use 0 for auto-detection).
            See :const:`~hypershell.client.DEFAULT_NUM_THREADS`.

        template (str, optional):
            Template command pattern.
            See :const:`~hypershell.client.DEFAULT_TEMPLATE`.

        cores (int, optional):
            Default number of cores to use for each task (default: none).
            May be overridden by inline-comment.

        memory (int, optional):
            Default memory in bytes to use for each task (default: none).
            May be overridden by inline-comment.

        client_cores (int, optional):
            Set core limit for clients (default: all available cores).

        client_memory (int, optional):
            Set memory limit for clients (default: all available memory).

        bundlesize (int optional):
            Size of task bundles returned to server.
            See :const:`~hypershell.server.DEFAULT_BUNDLESIZE`.

        bundlewait (int optional):
            Waiting period in seconds before forcing return of task bundle to server.
            See :const:`~hypershell.submit.DEFAULT_BUNDLEWAIT`.

        bind (tuple, optional):
            Bind address for server with port number (default: 0.0.0.0).
            Clients are told to dial the bind address, or this host's own name when it is 0.0.0.0
            (see :func:`~hypershell.cluster.launch.advertised_host`), unless `advertise` names one.
            See :const:`~hypershell.server.DEFAULT_PORT`.

        launcher (str, optional):
            Launcher program used to bring up clients on other hosts.
            Defaults to 'ssh'. Use `launcher_args` to provide command options.

        launcher_args (List[str], optional):
            Additional command-line arguments for launcher program.

        remote_exe (str, optional):
            Program name or path for remote executable.
            See :const:`~hypershell.cluster.ssh.DEFAULT_REMOTE_EXE`.

        export_env (bool, optional):
            If enabled, embed local configuration as environment variables
            and forward with client launch command to remote hosts.

        in_memory (bool, optional):
            If True, revert to basic in-memory queue.

        no_confirm (bool, optional):
            Disable client confirmation of tasks received.

        poll (int, optional):
            Polling interval in seconds between database queries if no tasks are available.
            See :const:`~hypershell.server.DEFAULT_SERVER_POLL`.

        forever_mode (bool, optional):
            Regardless of `source`, if enabled schedule forever.
            Conflicts with `restart_mode` and `in_memory`. Default is `False`.

        restart_mode (bool, optional):
            If `source` is empty, this option allows for the server to continue
            with scheduling from the database until complete.
            Conflicts with `in_memory`. Default is `False`.

        max_retries (int, optional):
            Number of allowed task retries.
            Default: ``server.attempts`` - 1, read when called.

        eager (bool, optional):
            When enabled tasks are retried immediately ahead scheduling new tasks.
            See :const:`~hypershell.server.DEFAULT_EAGER_MODE`.

        redirect_failures (IO, optional):
            Open file-like object to write failed tasks.

        delay_start (float, optional):
            Delay in seconds before connecting to server.
            See :const:`~hypershell.client.DEFAULT_DELAY`.

        capture (bool, optional):
            Isolate task <stdout> and <stderr> in discrete files (default: False).

        monitor (bool, optional):
            Track CPU cores and memory usage of each task (default: False).

        output (str, optional):
            Output destination template (`task.output`) handed to the launched clients by
            environment when they capture (default: none, the clients' own configuration).

        client_timeout (int, optional):
            Timeout in seconds before disconnecting from server.
            By default, the client waits for server tor request disconnect.

        task_timeout (int, optional):
            Task-level walltime limit in seconds (default: none).
            May be overridden by inline-comment.

        task_signalwait (int, optional):
            Signal escalation waiting period in seconds on task timeout.
            See :const:`~hypershell.client.DEFAULT_SIGNALWAIT`.

        ratelimit (float, optional):
            Maximum allowed tasks per second per client (default: none).
            There is no limit on task throughput unless specified.

        tls: (TLSConfig, optional):
            TLS configuration for queue interface.
            Clients must connect with compatible configuration.
            See :ref:`security <security>` documentation for details.

        zone (str, optional):
            Zone whose tasks the clients run (default: the default zone).
            Tasks this cluster submits are placed in the same zone.

        advertise (str, optional):
            Address the clients are told to dial, whatever the bind (default: the bind rule above).

        evict_after (int, optional):
            Period in seconds the server waits on a client's heartbeat before evicting it.
            See :const:`~hypershell.server.DEFAULT_EVICT`.

    Example:
        >>> from hypershell.cluster import SSHCluster
        >>> cluster = SSHCluster.new(
        ...     nodelist=['a00.cluster', 'a01.cluster', 'a02.cluster'],
        ...     restart_mode=True, max_retries=2, eager=True,
        ...     client_timeout=600, task_timeout=300, capture=True
        ... )
        >>> cluster.join()

    See Also:
        - :class:`~hypershell.server.ServerThread`
        - :meth:`~hypershell.cluster.ssh.run_ssh`
    """

    server: ServerThread
    clients: List[Popen]
    hosts: List[str]
    launches: List[ClientLaunch]
    advertised: Tuple[str, int]

    def __init__(self: SSHCluster,
                 source: Iterable[str] = None,
                 nodelist: List[str] = None,
                 num_threads: int = 1,
                 template: str = DEFAULT_TEMPLATE,
                 cores: int = None,
                 memory: int = None,
                 client_cores: int = None,
                 client_memory: int = None,
                 bundlesize: int = DEFAULT_BUNDLESIZE,
                 bundlewait: int = DEFAULT_BUNDLEWAIT,
                 bind: Tuple[str, int] = ('0.0.0.0', DEFAULT_PORT),
                 launcher: str = 'ssh',
                 launcher_args: List[str] = None,
                 remote_exe: str = DEFAULT_REMOTE_EXE,
                 export_env: bool = False,
                 in_memory: bool = False,
                 no_confirm: bool = False,
                 poll: int = DEFAULT_SERVER_POLL,
                 forever_mode: bool = False,
                 restart_mode: bool = False,
                 max_retries: Optional[int] = None,
                 eager: bool = False,
                 redirect_failures: IO = None,
                 delay_start: float = DEFAULT_DELAY,
                 capture: bool = False,
                 monitor: bool = False,
                 client_timeout: int = None,
                 task_timeout: int = None,
                 task_signalwait: int = DEFAULT_SIGNALWAIT,
                 ratelimit: float = None,
                 from_json: bool = False,
                 tls: Optional[TLSConfig] = None,
                 zone: Optional[str] = None,
                 advertise: Optional[str] = None,
                 evict_after: int = DEFAULT_EVICT,
                 output: Optional[str] = None) -> None:
        """Initialize server and client threads."""
        if nodelist is None:
            raise AttributeError('Expected nodelist')
        auth = secrets.token_hex(64)
        # In JSON mode the template is expanded submit-side by the server; SSH clients
        # run the fully-resolved commands verbatim (avoids double expansion).
        client_template = DEFAULT_TEMPLATE if from_json else template
        self.server = ServerThread(source=source,
                                   task_cores=cores,
                                   task_memory=memory,
                                   task_timeout=task_timeout,
                                   bundlesize=bundlesize,
                                   bundlewait=bundlewait,
                                   in_memory=in_memory,
                                   no_confirm=no_confirm,
                                   poll=poll,
                                   address=bind,
                                   auth=auth,
                                   max_retries=max_retries,
                                   eager=eager,
                                   forever_mode=forever_mode,
                                   restart_mode=restart_mode,
                                   redirect_failures=redirect_failures,
                                   template=template,
                                   from_json=from_json,
                                   evict_after=evict_after,
                                   tls=tls)
        launcher = shlex.split(launcher)
        launcher_env = dict(Namespace.from_env('HYPERSHELL')) if export_env else {}
        if launcher_args is None:
            launcher_args = shlex.split(config.ssh.get('args', ''))
        # NOTE: checked once here, so a dropped `-n` is reported once, not once per host
        launcher, launcher_args = launcher[:1], ssh_launch_args([*launcher[1:], *launcher_args])
        self.advertised = (advertised_host(bind[0], advertise), bind[1])
        self.hosts = list(nodelist)
        self.launches = [
            client_launch(remote_exe, self.advertised, auth,
                          launcher=launcher, launcher_args=launcher_args,
                          ssh_host=host, ssh_exports=launcher_env,
                          num_threads=num_threads, bundlesize=bundlesize, bundlewait=bundlewait,
                          template=client_template, delay_start=delay_start,
                          task_signalwait=task_signalwait, no_confirm=no_confirm,
                          capture=capture, monitor=monitor,
                          client_cores=client_cores, client_memory=client_memory,
                          client_timeout=client_timeout, task_timeout=task_timeout,
                          ratelimit=ratelimit, tls_enabled=tls is not None, zone=zone,
                          output=output if (capture or monitor) else None)
            for host in self.hosts
        ]
        super().__init__(name='hypershell-cluster')

    @property
    def client_argv(self: SSHCluster) -> List[List[str]]:
        """Command line that launches the client on each host (holds no key)."""
        return [launch.argv for launch in self.launches]

    def run_with_exceptions(self: SSHCluster) -> None:
        """Start child threads, watch the client on every host until the server ends."""
        self.clients = []  # NOTE: empty for stop() until the clients are launched
        self.server.start()
        self.server.wait_scheduling()  # NOTE: clients never idle while a task file is read
        for launch in self.launches:
            log.debug('Launching client: ' + launch.describe())
            self.clients.append(launch.start(stdout=sys.stdout, stderr=sys.stderr))
        watch_launched(self.server, list(zip(self.hosts, self.clients)), self.advertised)
        self.server.join()

    def stop(self: SSHCluster, wait: bool = False, timeout: int = None) -> None:
        """Stop child threads before main thread (a server that has already ended is not stopped again)."""
        if self.server.is_alive():
            self.server.stop(wait=wait, timeout=timeout)
        for client in self.clients:
            client.terminate()
        super().stop(wait=wait, timeout=timeout)


class NodeList(list):
    """A list of hostnames."""

    group_pattern: re.Pattern = re.compile(r',(?![^[]*])')
    range_pattern: re.Pattern = re.compile(r'\[((\d+|\d+-\d+)(,(\d+|\d+-\d+))*)]')

    @classmethod
    def from_cmdline(cls: Type[NodeList], arg: str = None) -> NodeList:
        """Smart initialization via some command-line `arg`."""
        if not arg:
            return cls.from_config()
        if ',' in arg or cls.range_pattern.search(arg):
            return cls.from_pattern(arg)
        else:
            return cls([arg, ])

    @classmethod
    def from_config(cls: Type[NodeList], groupname: str = None) -> NodeList:
        """Load list of hostnames from configuration file."""

        if 'ssh' not in config:
            raise ConfigurationError('No `ssh` section found in configuration')
        if 'nodelist' not in config.ssh:
            raise ConfigurationError('No `ssh.nodelist` section found in configuration')

        label = blame(config, 'ssh', 'nodelist')
        nodelist = config.ssh.nodelist

        if groupname is None:
            if isinstance(nodelist, str):
                return cls.from_pattern(nodelist)
            elif isinstance(nodelist, list):
                return cls(nodelist)
            elif isinstance(nodelist, dict):
                raise ConfigurationError(f'SSH group unspecified but multiple groups in `ssh.nodelist` ({label})')
            else:
                raise ConfigurationError(f'Expected list for `ssh.nodelist` ({label})')

        if isinstance(nodelist, dict):
            nodelist = nodelist.get(groupname, None)
            if not nodelist:
                raise ConfigurationError(f'No list \'{groupname}\' found in `ssh.nodelist` section ({label})')
            elif isinstance(nodelist, str):
                return cls.from_pattern(nodelist)
            elif isinstance(nodelist, list):
                return cls(nodelist)
            else:
                raise ConfigurationError(f'Expected list for `ssh.nodelist.{groupname}` ({label})')
        else:
            raise ConfigurationError(f'Expected either list or section for `ssh.nodelist` ({label})')

    @classmethod
    def from_pattern(cls: Type[NodeList], pattern: str) -> NodeList:
        """Expand a `pattern` to multiple hostnames."""
        pattern = pattern.strip(',')
        if match := cls.group_pattern.search(pattern):
            idx = match.start()
            return cls(cls.from_pattern(pattern[0:idx]) + cls.from_pattern(pattern[idx+1:]))
        else:
            if match := cls.range_pattern.search(pattern):
                range_spec = match.group()
                prefix, suffix = pattern.split(range_spec)
                segments = cls.expand_pattern(range_spec)
                return cls([f'{prefix}{segment}{suffix}' for segment in segments])
            else:
                return cls([pattern, ])

    @staticmethod
    def expand_pattern(spec: str) -> List[str]:
        """Take a range spec (e.g., [4,6-8]) and expand to [4,6,7,8]."""
        spec = spec.strip('[]')
        result = []
        for group in spec.split(','):
            if '-' in group:
                start_chars, stop_chars = group.strip().split('-')
                apply_padding = str if start_chars[0] != '0' else lambda s: str(s).zfill(len(start_chars))
                start, stop = int(start_chars), int(stop_chars)
                if stop < start:
                    start, stop = stop, start
                result.extend([apply_padding(value) for value in range(start, stop + 1)])
            else:
                result.extend([group, ])
        return result


def compile_env() -> str:
    """
    The `NAME=value` words an SSH launch with `--env` exports, joined for a shell command line.

    Built by :func:`~hypershell.cluster.launch.ssh_env_exports` from the ``HYPERSHELL_*``
    environment: every value is shell-quoted, and the authentication key is never among them.
    """
    return ' '.join(ssh_env_exports(Namespace.from_env('HYPERSHELL')))
