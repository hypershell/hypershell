# SPDX-FileCopyrightText: 2026 Geoffrey Lentner
# SPDX-License-Identifier: Apache-2.0

"""
Captured output on object storage (`task.output = "s3://..."`, the `s3` backend of `core.io`).

Unit tests run against moto's in-process mock; integration tests run `hs` in subprocesses against a
moto server on a loopback port, reached through `AWS_ENDPOINT_URL`. No test reaches AWS or reads a
real credential: every test runs with dummy keys, the AWS configuration files pointed at /dev/null
and instance metadata disabled.
"""


# Type annotations
from __future__ import annotations
from typing import Dict, Iterator, List, Tuple

# Standard libs
import os
import sys
import json
import logging
import threading
from pathlib import Path
from queue import Queue
from datetime import datetime
from subprocess import run, PIPE, DEVNULL

# External libs
import pytest
from pytest import mark, fixture
from cmdkit.app import exit_status
from cmdkit.config import Configuration, ConfigurationError, Namespace

# Internal libs
from tests import main, create_taskfile
from hypershell.core import io as output_io
from hypershell.core.io import s3


BUCKET = 'hs-test'
"""Bucket the tests create (a placeholder name; only moto ever sees it)."""

TASK_ID = '0193e7a8-1234-7abc-8def-0123456789ab'


@fixture
def aws_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Dummy credentials and no AWS configuration from the developer's machine."""
    for name in [name for name in os.environ if name.startswith('AWS_')]:
        monkeypatch.delenv(name)
    monkeypatch.setenv('AWS_ACCESS_KEY_ID', 'testing')
    monkeypatch.setenv('AWS_SECRET_ACCESS_KEY', 'testing')
    monkeypatch.setenv('AWS_DEFAULT_REGION', 'us-east-1')
    monkeypatch.setenv('AWS_CONFIG_FILE', os.devnull)
    monkeypatch.setenv('AWS_SHARED_CREDENTIALS_FILE', os.devnull)
    monkeypatch.setenv('AWS_EC2_METADATA_DISABLED', 'true')


@fixture
def fresh_backend(monkeypatch: pytest.MonkeyPatch) -> s3.S3Destination:
    """A new `s3` backend in the registry, so no client made under another test's mock is reused."""
    backend = s3.S3Destination()
    monkeypatch.setitem(output_io.REGISTRY, 's3', backend)
    return backend


@fixture
def mock_s3(aws_env: None, fresh_backend: s3.S3Destination) -> Iterator[object]:
    """Moto's in-process mock with the test bucket created; yields a client."""
    from moto import mock_aws
    with mock_aws():
        client = s3.make_client()
        client.create_bucket(Bucket=BUCKET)
        yield client


@fixture
def moto_server(aws_env: None, monkeypatch: pytest.MonkeyPatch) -> Iterator[object]:
    """A moto server on a free loopback port, named by `AWS_ENDPOINT_URL`; yields a client."""
    from moto.server import ThreadedMotoServer
    server = ThreadedMotoServer(ip_address='127.0.0.1', port=0, verbose=False)
    server.start()
    try:
        host, port = server.get_host_and_port()
        monkeypatch.setenv('AWS_ENDPOINT_URL', f'http://{host}:{port}')
        client = s3.make_client()
        client.create_bucket(Bucket=BUCKET)
        yield client
    finally:
        server.stop()


@fixture
def boto3_shadow(tmp_path: Path) -> Path:
    """A folder that, first on `PYTHONPATH`, makes boto3 fail to import, as without the "s3" extra."""
    shadow = tmp_path / 'shadow'
    shadow.mkdir()
    (shadow / 'boto3.py').write_text('raise ImportError("boto3 hidden by the test")\n')
    return shadow


def read_object(client: object, uri: str) -> bytes:
    """The content of the object at `uri`."""
    bucket, key = s3.split_s3_uri(uri)
    return client.get_object(Bucket=bucket, Key=key)['Body'].read()  # noqa: client is a boto3 client


@mark.unit
@mark.parametrize('uri, bucket, key', [
    ('s3://hs-test/out/a.out', 'hs-test', 'out/a.out'),
    ('s3://hs-test/run?x=1#frag/a.out', 'hs-test', 'run?x=1#frag/a.out'),
    ('s3://hs-test/', 'hs-test', ''),
    ('s3://hs-test', 'hs-test', ''),
    ('s3://hs-test/a b/%20/c', 'hs-test', 'a b/%20/c'),
    ('S3://hs-test/a', 'hs-test', 'a'),
])
def test_split_s3_uri(uri: str, bucket: str, key: str) -> None:
    """A URI splits at its first slash, and the key is kept verbatim (never parsed as a URL)."""
    assert s3.split_s3_uri(uri) == (bucket, key)


@mark.unit
@mark.parametrize('value', ['ftp://hs-test/', '/tmp/out', 's3:///key', 's3://', None])
def test_split_s3_uri_refuses(value: object) -> None:
    """Anything but an s3:// URI with a bucket is refused."""
    with pytest.raises(ValueError):
        s3.split_s3_uri(value)  # noqa: type deliberately wrong for None


@mark.unit
def test_join_s3_uri() -> None:
    """A prefix is a folder whether or not it ends in a slash."""
    assert s3.join_s3_uri('s3://hs-test/run/', 'a.out') == 's3://hs-test/run/a.out'
    assert s3.join_s3_uri('s3://hs-test/run', 'a.out') == 's3://hs-test/run/a.out'
    assert s3.join_s3_uri('s3://hs-test', 'a.out') == 's3://hs-test/a.out'


@mark.unit
def test_registered() -> None:
    """`s3` is a registered scheme, and a template naming a bucket passes the start check."""
    assert 's3' in output_io.schemes()
    assert isinstance(output_io.backend_for('s3://hs-test/x'), s3.S3Destination)
    assert output_io.check_template('s3://hs-test/{group}/') == 's3://hs-test/{group}/'
    with pytest.raises(ValueError, match='No bucket'):
        output_io.check_template('s3:///{group}/')


def output_config(value: object) -> Configuration:
    """Configuration whose `task.output` comes from the environment."""
    return Configuration(default={'task': {'output': '<none>'}}, env={'task': {'output': value}})


@mark.unit
def test_require_s3_without_boto3(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without boto3, an s3:// destination or retrieval names the "s3" extra (a runtime error, not exit 3)."""
    monkeypatch.setitem(sys.modules, 'boto3', None)
    with pytest.raises(RuntimeError, match=r'Missing optional dependency "boto3" \(the "s3" extra\)'):
        s3.require_s3()
    with pytest.raises(RuntimeError, match='the "s3" extra') as info:
        output_io.configured_destination(output_config('s3://hs-test/'))
    assert not isinstance(info.value, ConfigurationError)
    with pytest.raises(RuntimeError, match='the "s3" extra'):
        output_io.open('s3://hs-test/a.out')


@mark.unit
def test_put_and_read_back(mock_s3: object, tmp_path: Path) -> None:
    """A put stores the file as `<prefix>/<name>` with a content type by extension; open streams it back
    byte for byte; exists and delete act on the object."""
    data = b'line one\n\xff\xfe\x00 binary\n'
    for ext, kind in [('out', 'text/plain'), ('err', 'text/plain'), ('csv', 'text/csv')]:
        path = tmp_path / f'{TASK_ID}.{ext}'
        path.write_bytes(data)
        uri = output_io.put(str(path), 's3://hs-test/run', f'{TASK_ID}.{ext}')
        assert uri == f's3://hs-test/run/{TASK_ID}.{ext}'
        assert read_object(mock_s3, uri) == data
        assert mock_s3.head_object(Bucket=BUCKET, Key=f'run/{TASK_ID}.{ext}')['ContentType'] == kind
        assert path.exists()  # The spool is never removed by a put
        with output_io.open(uri, host='elsewhere') as stream:
            assert stream.read() == data
        assert output_io.exists(uri)
        output_io.delete(uri)
        assert not output_io.exists(uri)
        output_io.delete(uri)  # Already gone: not an error
    assert not output_io.exists('s3://hs-missing/a.out')


@mark.unit
def test_put_empty_file(mock_s3: object, tmp_path: Path) -> None:
    """An empty stream is still an object."""
    path = tmp_path / 'empty.err'
    path.write_bytes(b'')
    uri = output_io.put(str(path), 's3://hs-test/', 'empty.err')
    assert read_object(mock_s3, uri) == b''


@mark.unit
def test_put_failure_is_one_line(mock_s3: object, tmp_path: Path) -> None:
    """Storing to a missing bucket raises one `S3Error` line naming the object."""
    path = tmp_path / 'a.out'
    path.write_bytes(b'x')
    with pytest.raises(s3.S3Error, match=r'^Could not store s3://hs-missing/run/a.out: ') as info:
        output_io.put(str(path), 's3://hs-missing/run/', 'a.out')
    assert '\n' not in str(info.value)


@mark.unit
def test_open_missing_is_one_line(mock_s3: object) -> None:
    """A missing object or bucket is a one-line `S3Error` naming the code."""
    with pytest.raises(s3.S3Error, match=r'^Could not fetch s3://hs-test/run/b.out: NoSuchKey'):
        output_io.open('s3://hs-test/run/b.out')
    with pytest.raises(s3.S3Error, match=r'^Could not fetch s3://hs-missing/a.out: NoSuchBucket'):
        output_io.open('s3://hs-missing/a.out')


@mark.unit
def test_open_without_credentials(aws_env: None, fresh_backend: s3.S3Destination,
                                  monkeypatch: pytest.MonkeyPatch) -> None:
    """With no credentials anywhere, retrieval fails with one line naming the cause."""
    monkeypatch.delenv('AWS_ACCESS_KEY_ID')
    monkeypatch.delenv('AWS_SECRET_ACCESS_KEY')
    monkeypatch.setenv('AWS_ENDPOINT_URL', 'http://127.0.0.1:9')  # Never reached: signing fails first
    with pytest.raises(s3.S3Error, match='NoCredentialsError'):
        output_io.open('s3://hs-test/a.out')


@mark.unit
def test_multipart_upload(mock_s3: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A file above the multipart threshold is sent in parts and arrives whole."""
    monkeypatch.setattr(s3, 'MULTIPART_THRESHOLD', 5 * 1024 ** 2)
    monkeypatch.setattr(s3, 'MULTIPART_CHUNKSIZE', 5 * 1024 ** 2)
    data = os.urandom(11 * 1024 ** 2)
    path = tmp_path / 'large.out'
    path.write_bytes(data)
    uri = output_io.put(str(path), 's3://hs-test/', 'large.out')
    head = mock_s3.head_object(Bucket=BUCKET, Key='large.out')
    assert head['ETag'].strip('"').endswith('-3')  # Three parts: 5 + 5 + 1 MiB
    with output_io.open(uri) as stream:
        assert stream.read() == data


@mark.unit
def test_client_per_thread(mock_s3: object, fresh_backend: s3.S3Destination) -> None:
    """Each thread uses a client of its own, made once (a boto3 session is not thread-safe)."""
    seen: List[object] = []
    def use() -> None:
        seen.extend([fresh_backend.client, fresh_backend.client])
    threads = [threading.Thread(target=use) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert seen[0] is seen[1] and seen[2] is seen[3] and seen[0] is not seen[2]


def new_task(args: str = 'echo hello', **fields) -> object:
    """A task as a client receives it."""
    from hypershell.data.model import Task
    task = Task.new(args=args)
    for name, value in fields.items():
        setattr(task, name, value)
    return task


def run_executor(tasks: List[object], **options) -> List[object]:
    """Run one executor thread over `tasks` to completion; return the tasks it put out."""
    from hypershell.client import TaskThread
    inbound, outbound = Queue(), Queue()
    for task in tasks:
        inbound.put(task)
    inbound.put(None)
    thread = TaskThread(id=1, inbound=inbound, outbound=outbound, **options)
    thread.start()
    thread.join(timeout=60)
    assert not thread.is_alive()
    return [outbound.get_nowait() for _ in range(outbound.qsize())]


@fixture
def client_lib(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the client's spool at a temporary folder; return the spool root."""
    lib = tmp_path / 'lib'
    monkeypatch.setattr(output_io, 'default_path', Namespace({**output_io.default_path, 'lib': str(lib)}))
    return lib / 'task'


COLUMNS: Tuple[Tuple[str, str], ...] = (('outpath', 'out'), ('errpath', 'err'), ('csvpath', 'csv'))


@mark.unit
def test_executor_uploads(mock_s3: object, client_lib: Path) -> None:
    """A task run with an s3:// destination records each object's URI; the spool is kept (the default)."""
    now = datetime.now().astimezone()
    task, = run_executor([new_task("printf 'one\\377'; echo two >&2", submit_time=now)],
                         capture=True, destination='s3://hs-test/{attempt}/')
    assert task.exit_status == 0
    assert task.outpath == f's3://hs-test/1/{task.id}.out'
    assert task.errpath == f's3://hs-test/1/{task.id}.err'
    assert task.csvpath is None  # Not monitored
    assert read_object(mock_s3, task.outpath) == b'one\xff'
    assert read_object(mock_s3, task.errpath) == b'two\n'
    assert Path(output_io.spool_path(task.id, 'out')).read_bytes() == b'one\xff'


@mark.unit
def test_upload_failure_keeps_spool(mock_s3: object, client_lib: Path, caplog: pytest.LogCaptureFixture) -> None:
    """With the bucket missing, each task keeps its spool paths, its exit status is its own, and the
    executor goes on to the next task."""
    caplog.set_level(logging.ERROR, logger='hypershell')
    now = datetime.now().astimezone()
    tasks = [new_task('echo one; echo two >&2', submit_time=now), new_task('exit 3', submit_time=now)]
    done = run_executor(tasks, capture=True, monitor=True, destination='s3://hs-missing/run/')
    assert [task.id for task in done] == [task.id for task in tasks]
    assert [task.exit_status for task in done] == [0, 3]
    for task in done:
        for column, ext in COLUMNS:
            assert getattr(task, column) == output_io.spool_path(task.id, ext)
            assert os.path.exists(getattr(task, column))
    assert Path(done[0].outpath).read_text() == 'one\n'
    failures = [record.getMessage() for record in caplog.records if 'Output push failed' in record.getMessage()]
    assert len(failures) == 6 and all('s3://hs-missing/run/' in message for message in failures)


def quiet_env(**extra: str) -> Dict[str, str]:
    """This process's environment with logging limited to warnings, so <stderr> holds only task output."""
    return {**os.environ, 'HYPERSHELL_LOGGING_LEVEL': 'WARNING', **extra}


def raw(argv: List[str], **extra: str) -> Tuple[int, bytes, bytes]:
    """Run `argv`; its exit status and its output streams as bytes."""
    proc = run(argv, stdout=PIPE, stderr=PIPE, stdin=DEVNULL, env=quiet_env(**extra), timeout=120)
    return proc.returncode, proc.stdout, proc.stderr


def list_rows() -> List[Dict[str, object]]:
    """Every task's id, arguments, exit status and output locators, from `hs list`."""
    rc, stdout, stderr = main(['hs', 'list', 'id', 'args', 'exit_status', 'outpath', 'errpath', 'csvpath',
                               '--format', 'json'])
    assert rc == exit_status.success, stderr
    return json.loads(stdout)


TASKS: Dict[str, int] = {f"printf '\\377\\000out-{n}\\n'; printf '\\376err-{n}\\n' >&2": n for n in range(3)}


def run_capture(temp_site: Path, output: str, *options: str) -> Tuple[int, bytes, bytes]:
    """`hs cluster --capture` over `TASKS` with `task.output` given by its variable."""
    taskfile = create_taskfile(temp_site, list(TASKS))
    return raw(['hs', 'cluster', str(taskfile), '-N2', '--capture', *options], HYPERSHELL_TASK_OUTPUT=output)


@mark.integration
def test_cluster_capture_to_s3(temp_site: Path, moto_server: object) -> None:
    """`hs cluster --capture --monitor` uploads every task's files, and `hs info` reads them back from another
    process byte for byte, from the store alone."""
    rc, _, stderr = run_capture(temp_site, 's3://hs-test/{group}/', '--monitor')
    assert rc == exit_status.success, stderr
    rows = list_rows()
    assert len(rows) == len(TASKS)
    for row in rows:
        n = TASKS[row['args']]
        assert row['exit_status'] == 0
        for column, ext in COLUMNS:
            assert row[column] == f's3://hs-test/0/{row["id"]}.{ext}'
        for path in Path(temp_site).rglob(f'{row["id"]}.*'):
            path.unlink()  # Read from the store alone
        assert raw(['hs', 'info', row['id'], '--stdout']) == (exit_status.success, b'\xff\x00out-%d\n' % n, b'')
        assert raw(['hs', 'info', row['id'], '--stderr']) == (exit_status.success, b'', b'\xfeerr-%d\n' % n)
        rc, stdout, stderr = raw(['hs', 'info', row['id'], '--perf'])
        assert rc == exit_status.success and stdout.startswith(b'time,cores,memory\n'), stderr


@mark.integration
def test_cluster_capture_to_missing_bucket(temp_site: Path, moto_server: object) -> None:
    """With the bucket missing, the run succeeds, each task records its spool paths, and `hs info` reads them."""
    rc, _, stderr = run_capture(temp_site, 's3://hs-missing/')
    assert rc == exit_status.success, stderr
    assert b'Output push failed' in stderr
    for row in list_rows():
        n = TASKS[row['args']]
        assert row['exit_status'] == 0
        for column in ('outpath', 'errpath'):
            assert not s3.is_s3_uri(row[column]) and os.path.isfile(row[column])
        assert raw(['hs', 'info', row['id'], '--stdout']) == (exit_status.success, b'\xff\x00out-%d\n' % n, b'')


def spool_files(site: Path) -> List[Path]:
    """Every captured file left under the site (the spool and any flat copy)."""
    return [path for path in Path(site).rglob('*') if path.is_file() and path.suffix in ('.out', '.err', '.csv')]


@mark.integration
def test_cluster_s3_spool_keep_zero(temp_site: Path, moto_server: object) -> None:
    """With `task.spool_keep = 0` under s3://, each task's spool files are removed once its results are
    handed over, and `hs info` reads the objects."""
    rc, _, stderr = raw(['hs', 'cluster', str(create_taskfile(temp_site, list(TASKS))), '-N2', '--capture',
                         '--monitor'], HYPERSHELL_TASK_OUTPUT='s3://hs-test/{group}/', HYPERSHELL_TASK_SPOOL_KEEP='0')
    assert rc == exit_status.success, stderr
    assert spool_files(temp_site) == []
    for row in list_rows():
        n = TASKS[row['args']]
        assert row['outpath'] == f's3://hs-test/0/{row["id"]}.out'
        assert raw(['hs', 'info', row['id'], '--stdout']) == (exit_status.success, b'\xff\x00out-%d\n' % n, b'')


@mark.integration
def test_cluster_s3_failure_keeps_spool(temp_site: Path, moto_server: object) -> None:
    """With `task.spool_keep = 0` and the bucket missing, nothing was stored, so every spool file stays."""
    rc, _, stderr = raw(['hs', 'cluster', str(create_taskfile(temp_site, list(TASKS))), '-N2', '--capture'],
                        HYPERSHELL_TASK_OUTPUT='s3://hs-missing/', HYPERSHELL_TASK_SPOOL_KEEP='0')
    assert rc == exit_status.success, stderr
    assert len(spool_files(temp_site)) == 2 * len(TASKS)


@mark.integration
def test_info_missing_object(temp_site: Path, moto_server: object) -> None:
    """An object removed from the bucket is a one-line error from `hs info` and `hs run`'s reader, not a traceback."""
    rc, _, stderr = run_capture(temp_site, 's3://hs-test/')
    assert rc == exit_status.success, stderr
    row = list_rows()[0]
    moto_server.delete_object(Bucket=BUCKET, Key=f'{row["id"]}.out')
    rc, stdout, stderr = raw(['hs', 'info', row['id'], '--stdout'])
    assert rc == exit_status.runtime_error and stdout == b''
    assert f'Could not fetch s3://hs-test/{row["id"]}.out: NoSuchKey'.encode() in stderr
    assert b'Traceback' not in stderr


@mark.integration
def test_missing_extra(temp_site: Path, moto_server: object, boto3_shadow: Path) -> None:
    """Without the "s3" extra, capture to s3:// refuses to start and retrieval names the extra."""
    rc, _, stderr = raw(['hs', 'cluster', str(create_taskfile(temp_site, ['echo kept'], filename='one.in')),
                         '--capture'], HYPERSHELL_TASK_OUTPUT='s3://hs-test/', PYTHONPATH=str(boto3_shadow))
    assert rc == exit_status.runtime_error
    assert b'Missing optional dependency "boto3" (the "s3" extra)' in stderr
    assert b'Traceback' not in stderr
    assert main(['hs', 'list', '--count'])[1] == '0'  # Refused before submitting
    rc, _, stderr = run_capture(temp_site, 's3://hs-test/')
    assert rc == exit_status.success, stderr
    row = list_rows()[0]
    assert s3.is_s3_uri(row['outpath'])
    rc, _, stderr = raw(['hs', 'info', row['id'], '--stdout'], PYTHONPATH=str(boto3_shadow))
    assert rc == exit_status.runtime_error
    assert b'Missing optional dependency "boto3" (the "s3" extra)' in stderr
    assert b'Traceback' not in stderr
