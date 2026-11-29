# SPDX-FileCopyrightText: 2026 Geoffrey Lentner
# SPDX-License-Identifier: Apache-2.0

"""
Captured output in files (``file://``).

A ``file://`` locator is recorded on the task row as a bare absolute path, as every release before
2.10 recorded it. ``file:///path`` and ``file://localhost/path`` name the same file on this host;
``file://host/path`` names a file on another host, read over SFTP. Stored copies are sharded by
task id under the destination directory, as the spool is.
"""


# Type annotations
from __future__ import annotations
from typing import BinaryIO, Optional, Tuple

# Standard libs
import io
import os
import shutil
import builtins
import threading
from urllib.parse import unquote

# Internal libs
from hypershell.core.io import Destination, SCHEME_PATTERN, scheme_of, shard, spool_root
from hypershell.core.logging import Logger, HOSTNAME

# Public interface
__all__ = ['FileDestination', 'split_file', 'LOCAL_HOSTS']

# Initialize logger
log = Logger.with_name(__name__)


LOCAL_HOSTS = ('', 'localhost')
"""Host parts of a ``file://`` URL that name this host."""


def split_file(value: str) -> Tuple[Optional[str], str]:
    """
    Host and path of a ``file://`` URL or a bare path.

    The host is None for a file on this host. A URL's path is percent-decoded; a bare path is
    taken as written.
    """
    if scheme_of(value) != 'file':
        raise ValueError(f'Not a file path or file:// URL: {value!r}')
    if SCHEME_PATTERN.match(value) is None:
        return None, value
    host, _, path = value[len('file://'):].partition('/')
    return (None if host.lower() in LOCAL_HOSTS else host), unquote(f'/{path}')


class RemoteFile(io.RawIOBase):
    """A file read over SFTP, which closes its connection when closed."""

    def __init__(self: RemoteFile, handle: object, connection: object) -> None:
        """Wrap the open SFTP file `handle` and the `connection` it came from."""
        super().__init__()
        self.handle = handle
        self.connection = connection

    def readable(self: RemoteFile) -> bool:
        return True

    def readinto(self: RemoteFile, buffer: memoryview) -> int:
        """Read up to the length of `buffer` into it; return the count read (0 at the end)."""
        data = self.handle.read(len(buffer))
        buffer[:len(data)] = data
        return len(data)

    def close(self: RemoteFile) -> None:
        """Close the file and its connection."""
        if not self.closed:
            try:
                self.handle.close()
            finally:
                self.connection.close()
        super().close()


def open_remote(host: str, path: str) -> BinaryIO:
    """Stream `path` from `host` over SFTP; no copy is kept."""
    from hypershell.core.remote import SSHConnection  # Loaded only when output is on another host
    log.debug(f'Reading over SFTP ({host}:{path})')
    connection = SSHConnection(host)
    try:
        connection.open()
        handle = connection.open_file(path, mode='rb')
    except BaseException:
        connection.close()
        raise
    return io.BufferedReader(RemoteFile(handle, connection))


class FileDestination(Destination):
    """Captured output in files, on this host or (for reading) another."""

    scheme = 'file'

    def put(self: FileDestination, path: str, destination: str, name: str) -> str:
        """
        Copy `path` to the shard for `name` under the directory `destination`; return the copy's path.

        The copy is written under a temporary name and moved into place, so no reader sees a
        partial file. When the target is `path` itself nothing is written.
        """
        host, root = split_file(destination)
        if host is not None:
            raise ValueError(f'Cannot store output on another host ({destination})')
        task_id = name.rsplit('.', 1)[0]
        target = os.path.join(root, *shard(task_id), name)
        if os.path.abspath(target) == os.path.abspath(path):
            return path
        os.makedirs(os.path.dirname(target), exist_ok=True)
        if os.path.exists(target) and os.path.samefile(target, path):
            return path
        partial = f'{target}.part-{os.getpid()}-{threading.get_ident()}'
        try:
            shutil.copyfile(path, partial)
            os.replace(partial, target)
        except BaseException:
            try:
                os.remove(partial)
            except OSError:
                pass
            raise
        return target

    def open(self: FileDestination, locator: str, host: Optional[str] = None) -> BinaryIO:
        """
        The file at `locator`, from wherever it can be read.

        A path on this host is read where it is; failing that, the reader's own flat spool file of
        the same name (where releases before 2.10 kept copies fetched from other hosts); failing
        that, when `host` is another host, the path is streamed from it over SFTP.
        """
        remote, path = split_file(locator)
        if remote is not None:
            return open_remote(remote, path)
        if os.path.exists(path):
            return builtins.open(path, mode='rb')
        flat = os.path.join(spool_root(), os.path.basename(path))
        if os.path.exists(flat):
            return builtins.open(flat, mode='rb')
        if host and host != HOSTNAME:
            return open_remote(host, path)
        raise FileNotFoundError(f'Output not found: {path}' + (f' (client host {host})' if host else ''))

    def exists(self: FileDestination, locator: str) -> bool:
        """True when the file at `locator` exists (checked over SFTP for another host)."""
        remote, path = split_file(locator)
        if remote is None:
            return os.path.exists(path)
        from hypershell.core.remote import SSHConnection
        with SSHConnection(remote) as connection:
            connection.open_sftp()
            try:
                connection.sftp.stat(path)
                return True
            except FileNotFoundError:
                return False

    def delete(self: FileDestination, locator: str) -> None:
        """Remove the file at `locator` on this host; one already gone is not an error."""
        remote, path = split_file(locator)
        if remote is not None:
            raise ValueError(f'Cannot remove output on another host ({locator})')
        try:
            os.remove(path)
        except FileNotFoundError:
            pass

    def check(self: FileDestination, template: str) -> None:
        """A ``file://`` destination names a directory on this host by an absolute path."""
        host, path = split_file(template)
        if host is not None:
            raise ValueError(f'A file:// destination must be on this host (file:///path), not {host!r}: {template!r}')
        if not path.startswith('/'):
            raise ValueError(f'A file destination must be an absolute path: {template!r}')
