# SPDX-FileCopyrightText: 2026 Geoffrey Lentner
# SPDX-License-Identifier: Apache-2.0

"""
Captured task output: where it is spooled, where it is stored, and how it is read back.

A client spools each task's captured files locally (:func:`spool_path`, :func:`open_spool`), then
puts them at a destination and records the locator it gets back on the task row. Every reader opens
that locator through :func:`open`, whatever the scheme. A destination or locator names its scheme
as a URL does (``s3://bucket/prefix``); a value without one is a path, read as ``file://``.

Schemes register a :class:`Destination` backend (:func:`register`): ``file`` (local and shared
filesystems, SFTP for reading from another host) and ``s3`` (S3 and S3-compatible stores, the "s3"
extra). A backend loads its own dependencies only when used.
"""


# Type annotations
from __future__ import annotations
from typing import BinaryIO, Dict, Final, IO, Optional, Tuple

# Standard libs
import os
import re
import builtins
from abc import ABC, abstractmethod

# External libs
from cmdkit.config import Configuration, ConfigurationError

# Internal libs
from hypershell.core.platform import default_path
from hypershell.core.config import config, blame, PARAM_UNSET

# Public interface
__all__ = ['Destination', 'UnknownScheme', 'register', 'scheme_of', 'backend_for', 'schemes',
           'put', 'open', 'exists', 'delete', 'check_template', 'configured_destination',
           'shard', 'spool_root', 'spool_path', 'open_spool', 'SHARD_WIDTH']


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
    value = base.task.get('output', PARAM_UNSET)
    if value is None or value == '' or value == PARAM_UNSET:
        return None
    try:
        return check_template(str(value))
    except (ValueError, UnknownScheme) as error:
        source = blame(base, 'task', 'output')
        origin = f' ({source})' if source else ''
        raise ConfigurationError(f'Bad task.output destination{origin}: {error}') from error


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


def open_spool(path: str, mode: str = 'w') -> IO:
    """Open the spool file at `path` for writing, making its directories as needed."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    return builtins.open(path, mode=mode)


# Backends registered at import (each loads its own dependencies only when used).
from hypershell.core.io.file import FileDestination  # noqa: E402 (needs the definitions above)
from hypershell.core.io.s3 import S3Destination  # noqa: E402 (boto3 is imported only on use)
register('file', FileDestination())
register('s3', S3Destination())
