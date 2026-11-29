# SPDX-FileCopyrightText: 2026 Geoffrey Lentner
# SPDX-License-Identifier: Apache-2.0

"""
Captured output on S3 or an S3-compatible object store (``s3://``, the "s3" extra).

Credentials, region and endpoint come from the standard AWS configuration chain (environment,
shared config and credentials files, profiles, SSO, instance metadata), so an S3-compatible store
works through ``AWS_ENDPOINT_URL`` with no setting of our own. `boto3` is imported only when an
object is stored, checked or read, never when HyperShell starts.
"""


# Type annotations
from __future__ import annotations
from typing import Any, BinaryIO, Final, Optional, Tuple

# Standard libs
import io
import threading

# Internal libs
from hypershell.core.io import Destination

# Public interface
__all__ = ['S3Destination', 'S3Error', 'SCHEME', 'is_s3_uri', 'split_s3_uri', 'join_s3_uri', 'require_s3',
           'make_client', 'upload', 'content_type']


SCHEME: Final[str] = 's3://'
"""Prefix of every object URI."""

MISSING_EXTRA: Final[str] = 'Missing optional dependency "boto3" (the "s3" extra) needed for s3:// output'
"""Guidance given when an s3:// destination or output is used without boto3 installed."""

CONNECT_TIMEOUT: Final[int] = 10
"""Seconds to wait for a connection to the store, per attempt."""

READ_TIMEOUT: Final[int] = 60
"""Seconds to wait on a read from the store, per attempt."""

MAX_ATTEMPTS: Final[int] = 3
"""Attempts per request (botocore's standard retry mode), which bounds a stalled upload."""

MAX_CONCURRENCY: int = 4
"""Threads one upload uses for the parts of a multipart transfer."""

MULTIPART_THRESHOLD: int = 8 * 1024 ** 2
"""Size in bytes above which an upload is sent in parts (the boto3 default)."""

MULTIPART_CHUNKSIZE: int = 8 * 1024 ** 2
"""Size in bytes of each part of a multipart upload (the boto3 default; S3's minimum is 5 MiB)."""

CONTENT_TYPES: Final[dict] = {'out': 'text/plain', 'err': 'text/plain', 'csv': 'text/csv'}
"""Content type of a stored object by its extension; any other is binary."""


class S3Error(RuntimeError):
    """An object could not be stored, checked, read or removed."""


def is_s3_uri(value: Any) -> bool:
    """True when `value` is a string naming an object store location (``s3://...``, any letter case)."""
    return isinstance(value, str) and value[:len(SCHEME)].lower() == SCHEME


def split_s3_uri(uri: str) -> Tuple[str, str]:
    """
    Bucket and key of `uri`.

    The key is everything after the first slash, verbatim: a ``?`` or ``#`` in it is part of the
    key, never a query or fragment, so the URI is never parsed as a URL.
    """
    if not is_s3_uri(uri):
        raise ValueError(f'Not an s3:// URI: {uri!r}')
    bucket, _, key = uri[len(SCHEME):].partition('/')
    if not bucket:
        raise ValueError(f'No bucket in {uri!r}')
    return bucket, key


def join_s3_uri(prefix: str, name: str) -> str:
    """The object `name` under `prefix`, which is taken as a folder whether or not it ends in a slash."""
    return prefix + name if prefix.endswith('/') else f'{prefix}/{name}'


def content_type(name: str) -> str:
    """Content type for the object `name`, by its extension."""
    return CONTENT_TYPES.get(name.rsplit('.', 1)[-1], 'application/octet-stream')


def require_s3() -> None:
    """Raise RuntimeError with guidance naming the "s3" extra when boto3 cannot be imported."""
    try:
        import boto3  # noqa: F401 (probe only)
    except ImportError as error:
        raise RuntimeError(MISSING_EXTRA) from error


def make_client() -> Any:
    """
    New S3 client from its own session, with bounded timeouts and retries.

    A boto3 session is not thread-safe, so each caller makes its own; the module-level
    ``boto3.client`` would share the default session.
    """
    require_s3()
    from boto3.session import Session
    from botocore.config import Config
    return Session().client('s3', config=Config(connect_timeout=CONNECT_TIMEOUT, read_timeout=READ_TIMEOUT,
                                                retries={'mode': 'standard', 'max_attempts': MAX_ATTEMPTS}))


def upload(client: Any, path: str, uri: str, kind: str) -> None:
    """Store the local file at `path` as the object `uri` (content type `kind`), in parts when it is large."""
    require_s3()
    from boto3.s3.transfer import TransferConfig
    bucket, key = split_s3_uri(uri)
    client.upload_file(path, bucket, key, ExtraArgs={'ContentType': kind},
                       Config=TransferConfig(multipart_threshold=MULTIPART_THRESHOLD,
                                             multipart_chunksize=MULTIPART_CHUNKSIZE,
                                             max_concurrency=MAX_CONCURRENCY))


def failure(action: str, uri: str, error: Exception) -> S3Error:
    """One-line :class:`S3Error` for a failed `action` on `uri`, from a botocore error."""
    from botocore.exceptions import ClientError
    if isinstance(error, ClientError):
        info = error.response.get('Error', {})
        code = info.get('Code', 'Unknown')
        detail = info.get('Message')
        reason = f'{code} ({detail})' if detail else code
    else:
        reason = f'{error.__class__.__name__}: ' + str(error).replace('\n', ' ')
    return S3Error(f'Could not {action} {uri}: {reason}')


class ObjectStream(io.RawIOBase):
    """A stored object read as it arrives, from the body of `get_object`."""

    def __init__(self: ObjectStream, body: Any, uri: str) -> None:
        super().__init__()
        self.body = body
        self.uri = uri

    def readable(self: ObjectStream) -> bool:
        return True

    def readinto(self: ObjectStream, buffer: memoryview) -> int:
        """Read up to the length of `buffer` into it; return the count read (0 at the end)."""
        from botocore.exceptions import BotoCoreError, ClientError
        try:
            data = self.body.read(len(buffer))
        except (BotoCoreError, ClientError) as error:
            raise failure('read', self.uri, error) from error
        buffer[:len(data)] = data
        return len(data)

    def close(self: ObjectStream) -> None:
        if not self.closed:
            self.body.close()
        super().close()


class S3Destination(Destination):
    """
    Captured output as objects on S3 or an S3-compatible store.

    Each thread uses a client of its own, made on first use (a boto3 session is not thread-safe).
    """

    scheme = 's3'

    def __init__(self: S3Destination) -> None:
        self.local = threading.local()

    @property
    def client(self: S3Destination) -> Any:
        """This thread's client, made on first use."""
        if (client := getattr(self.local, 'client', None)) is None:
            client = self.local.client = make_client()
        return client

    def put(self: S3Destination, path: str, destination: str, name: str) -> str:
        """Store `path` as the object `name` under the prefix `destination`; return its URI."""
        require_s3()
        from botocore.exceptions import BotoCoreError, ClientError
        from boto3.exceptions import S3UploadFailedError
        uri = join_s3_uri(destination, name)
        try:
            upload(self.client, path, uri, content_type(name))
        except S3UploadFailedError as error:
            raise S3Error(f'Could not store {uri}: ' + str(error).replace('\n', ' ')) from error
        except (BotoCoreError, ClientError) as error:
            raise failure('store', uri, error) from error
        return uri

    def open(self: S3Destination, locator: str, host: Optional[str] = None) -> BinaryIO:
        """The object at `locator`, read as it arrives (`host` is not used)."""
        require_s3()
        from botocore.exceptions import BotoCoreError, ClientError
        bucket, key = split_s3_uri(locator)
        try:
            body = self.client.get_object(Bucket=bucket, Key=key)['Body']
        except (BotoCoreError, ClientError) as error:
            raise failure('fetch', locator, error) from error
        return io.BufferedReader(ObjectStream(body, locator))

    def exists(self: S3Destination, locator: str) -> bool:
        """True when the object at `locator` exists; a missing object or bucket is False."""
        require_s3()
        from botocore.exceptions import BotoCoreError, ClientError
        bucket, key = split_s3_uri(locator)
        try:
            self.client.head_object(Bucket=bucket, Key=key)
            return True
        except ClientError as error:
            status = error.response.get('ResponseMetadata', {}).get('HTTPStatusCode')
            if status == 404 or error.response.get('Error', {}).get('Code') in ('404', 'NoSuchKey', 'NoSuchBucket'):
                return False
            raise failure('check', locator, error) from error
        except BotoCoreError as error:
            raise failure('check', locator, error) from error

    def delete(self: S3Destination, locator: str) -> None:
        """Remove the object at `locator` (a missing object is not an error)."""
        require_s3()
        from botocore.exceptions import BotoCoreError, ClientError
        bucket, key = split_s3_uri(locator)
        try:
            self.client.delete_object(Bucket=bucket, Key=key)
        except (BotoCoreError, ClientError) as error:
            raise failure('remove', locator, error) from error

    def check(self: S3Destination, template: str) -> None:
        """An ``s3://`` destination names a bucket, and needs the "s3" extra."""
        split_s3_uri(template)
        require_s3()
