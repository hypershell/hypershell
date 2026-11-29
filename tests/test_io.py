# SPDX-FileCopyrightText: 2026 Geoffrey Lentner
# SPDX-License-Identifier: Apache-2.0

"""The captured-output layer (`hypershell.core.io`): schemes, the sharded spool, and `file://`."""


# Type annotations
from __future__ import annotations
from typing import List, Optional, Tuple

# Standard libs
import io
import os
import uuid
from pathlib import Path
from collections import Counter

# External libs
import pytest
from pytest import mark, fixture
from cmdkit.config import Namespace, Configuration

# Internal libs
from hypershell.core import io as output_io
from hypershell.core.io import file as file_io
from hypershell.core.logging import HOSTNAME


TASK_ID = '0193e7a8-1234-7abc-8def-0123456789ab'
"""A task id whose shards are ``89/ab``."""


@fixture
def reader_lib(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point this process's site library (and so its spool root) at a temporary folder; return the spool root."""
    lib = tmp_path / 'lib'
    monkeypatch.setattr(output_io, 'default_path', Namespace({**output_io.default_path, 'lib': str(lib)}))
    return lib / 'task'


@mark.unit
@mark.parametrize('value, scheme', [
    ('/abs/path/x.out', 'file'),
    ('relative/x.out', 'file'),
    ('2026-11-02.out', 'file'),
    ('file:///abs/x.out', 'file'),
    ('FILE://localhost/abs/x.out', 'file'),
    ('s3://bucket/key', 's3'),
    ('S3://bucket/key', 's3'),
    ('tar://archive/member', 'tar'),
    ('/odd/path://not-a-scheme', 'file'),
    ('1abc://not-a-scheme', 'file'),
])
def test_scheme_of(value: str, scheme: str) -> None:
    """A value names its scheme as a URL does; anything else is a path, which is `file`."""
    assert output_io.scheme_of(value) == scheme


@mark.unit
def test_registry() -> None:
    """`file` is always registered; an unknown scheme is a one-line runtime error naming it."""
    assert 'file' in output_io.schemes()
    assert isinstance(output_io.backend_for('/x'), file_io.FileDestination)
    with pytest.raises(output_io.UnknownScheme, match=r'^No backend for scheme "tar://" \(tar://a/b\)$'):
        output_io.backend_for('tar://a/b')
    assert issubclass(output_io.UnknownScheme, RuntimeError)


@mark.unit
def test_shard_layout(reader_lib: Path) -> None:
    """A spool file is `<lib>/task/<id[-4:-2]>/<id[-2:]>/<id>.<ext>`."""
    assert output_io.shard(TASK_ID) == ('89', 'ab')
    assert output_io.spool_path(TASK_ID, 'out') == str(reader_lib / '89' / 'ab' / f'{TASK_ID}.out')
    assert output_io.spool_path(TASK_ID, 'csv', root='/x') == f'/x/89/ab/{TASK_ID}.csv'


@mark.unit
@mark.parametrize('make_id', [uuid.uuid4, lambda: uuid.UUID(int=(0x0193E7A8_0000 << 80) | uuid.uuid4().int % (1 << 80))])
def test_shard_fan_out(make_id) -> None:
    """Every directory above the files holds at most 256 entries, and ids spread over the shards,
    time-ordered ids (a common leading timestamp) included."""
    ids = [str(make_id()) for _ in range(20_000)]
    top = Counter(output_io.shard(task_id)[0] for task_id in ids)
    second = Counter(output_io.shard(task_id) for task_id in ids)
    per_top = Counter(first for first, _ in second)
    assert len(top) <= 256 and max(per_top.values()) <= 256
    assert len(top) == 256  # 20,000 random ids reach every first-level shard
    assert max(second.values()) < 20  # About 0.3 per leaf on average


@mark.unit
def test_open_spool_makes_parents(tmp_path: Path) -> None:
    """Opening a spool file makes its shard directories."""
    path = output_io.spool_path(TASK_ID, 'out', root=str(tmp_path))
    with output_io.open_spool(path) as stream:
        print('hello', file=stream)
    assert Path(path).read_text() == 'hello\n'
    with output_io.open_spool(path) as stream:  # Again: the directories exist
        print('again', file=stream)
    assert Path(path).read_text() == 'again\n'


@mark.unit
@mark.parametrize('capture, monitor', [(False, False), (True, False), (False, True), (True, True)])
def test_task_env_names_spool(reader_lib: Path, capture: bool, monitor: bool) -> None:
    """A task's `TASK_*PATH` variables name its sharded spool files for what the client writes, and the flat
    paths of releases before 2.10 for the rest."""
    from hypershell.client import task_env
    from hypershell.data.model import Task
    task = Task.new(args='echo hello')
    env = task_env(task, capture=capture, monitor=monitor)
    for name, ext, written in [('TASK_OUTPATH', 'out', capture), ('TASK_ERRPATH', 'err', capture),
                               ('TASK_CSVPATH', 'csv', monitor)]:
        if written:
            assert env[name] == output_io.spool_path(task.id, ext)
            assert env[name].startswith(str(reader_lib / output_io.shard(task.id)[0]))
        else:
            assert env[name] == output_io.flat_path(task.id, ext) == str(reader_lib / f'{task.id}.{ext}')


@mark.unit
@mark.parametrize('value, host, path', [
    ('/abs/x.out', None, '/abs/x.out'),
    ('file:///abs/x.out', None, '/abs/x.out'),
    ('file://localhost/abs/x.out', None, '/abs/x.out'),
    ('file://LOCALHOST/abs/x.out', None, '/abs/x.out'),
    ('file:///abs/a%20b/x%3F.out', None, '/abs/a b/x?.out'),
    ('/abs/a%20b', None, '/abs/a%20b'),  # A bare path is taken as written
    ('file://node7/abs/x.out', 'node7', '/abs/x.out'),
])
def test_split_file(value: str, host: Optional[str], path: str) -> None:
    """A `file://` URL names a host (None for this one) and a percent-decoded path."""
    assert file_io.split_file(value) == (host, path)


@mark.unit
def test_split_file_refuses_other_schemes() -> None:
    with pytest.raises(ValueError):
        file_io.split_file('s3://bucket/key')


def spooled(tmp_path: Path, data: bytes = b'\xff\x00out\n') -> str:
    """A spool file for `TASK_ID` holding `data`; returns its path."""
    path = output_io.spool_path(TASK_ID, 'out', root=str(tmp_path / 'spool'))
    with output_io.open_spool(path, mode='wb') as stream:
        stream.write(data)
    return path


@mark.unit
@mark.parametrize('form', ['{}', 'file://{}', 'file://localhost{}'])
def test_file_put_copies_to_shard(tmp_path: Path, form: str) -> None:
    """A put copies the spool file into the destination's shard for the task and returns the copy's path."""
    path = spooled(tmp_path)
    destination = form.format(tmp_path / 'out')
    locator = output_io.put(path, destination, f'{TASK_ID}.out')
    assert locator == str(tmp_path / 'out' / '89' / 'ab' / f'{TASK_ID}.out')
    assert Path(locator).read_bytes() == b'\xff\x00out\n'
    assert Path(path).exists()  # The spool is never moved by a put
    assert sorted(p.name for p in Path(locator).parent.iterdir()) == [f'{TASK_ID}.out']  # No partial file left


@mark.unit
def test_file_put_identity(tmp_path: Path) -> None:
    """A put whose target is the spool file itself writes nothing and returns the spool path."""
    path = spooled(tmp_path)
    before = os.stat(path)
    assert output_io.put(path, str(tmp_path / 'spool'), f'{TASK_ID}.out') == path
    assert output_io.put(path, f'file://{tmp_path}/spool/', f'{TASK_ID}.out') == path
    assert os.stat(path).st_mtime_ns == before.st_mtime_ns


@mark.unit
def test_file_put_replaces(tmp_path: Path) -> None:
    """A put over an existing copy replaces it whole."""
    destination = str(tmp_path / 'out')
    output_io.put(spooled(tmp_path, b'first, and longer\n'), destination, f'{TASK_ID}.out')
    locator = output_io.put(spooled(tmp_path, b'second\n'), destination, f'{TASK_ID}.out')
    assert Path(locator).read_bytes() == b'second\n'


@mark.unit
def test_file_put_failure_leaves_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed copy raises and leaves neither the target nor a partial file."""
    def broken_copy(source: str, target: str) -> None:
        Path(target).write_bytes(b'partial')
        raise OSError(28, 'No space left on device')
    monkeypatch.setattr(file_io.shutil, 'copyfile', broken_copy)
    path = spooled(tmp_path)
    with pytest.raises(OSError, match='No space left'):
        output_io.put(path, str(tmp_path / 'out'), f'{TASK_ID}.out')
    assert list((tmp_path / 'out' / '89' / 'ab').iterdir()) == []


@mark.unit
def test_file_put_refuses_other_host(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match='another host'):
        output_io.put(spooled(tmp_path), 'file://node7/out', f'{TASK_ID}.out')


class FakeConnection:
    """A stand-in for an SSH connection that serves files from a dictionary."""

    def __init__(self: FakeConnection, host: str, files: dict, log: List[Tuple[str, str]]) -> None:
        self.host, self.files, self.log = host, files, log
        self.closed = False

    def open(self: FakeConnection) -> None:
        self.log.append(('open', self.host))

    def open_file(self: FakeConnection, path: str, mode: str = 'rb') -> io.BytesIO:
        assert mode == 'rb'
        self.log.append(('file', path))
        if path not in self.files:
            raise FileNotFoundError(2, 'No such file')
        return io.BytesIO(self.files[path])

    def close(self: FakeConnection) -> None:
        self.closed = True
        self.log.append(('close', self.host))


@fixture
def fake_sftp(monkeypatch: pytest.MonkeyPatch) -> Tuple[dict, List[Tuple[str, str]]]:
    """Replace SSH connections with `FakeConnection`; returns the files it serves and its log."""
    import hypershell.core.remote as remote
    files, log = {}, []
    monkeypatch.setattr(remote, 'SSHConnection', lambda host: FakeConnection(host, files, log))
    return files, log


@mark.unit
def test_file_open_here(tmp_path: Path, fake_sftp: tuple) -> None:
    """A path that exists here is read here, bytes unchanged, whatever the client host."""
    path = spooled(tmp_path)
    with output_io.open(path, host='node7') as stream:
        assert stream.read() == b'\xff\x00out\n'
    assert fake_sftp[1] == []


@mark.unit
def test_file_open_flat_fallback(reader_lib: Path, fake_sftp: tuple) -> None:
    """A path missing here is read from the reader's own flat spool file of that name (a 2.9 copy)."""
    reader_lib.mkdir(parents=True)
    (reader_lib / f'{TASK_ID}.out').write_bytes(b'kept copy\n')
    with output_io.open(f'/other/site/lib/task/{TASK_ID}.out', host='node7') as stream:
        assert stream.read() == b'kept copy\n'
    assert fake_sftp[1] == []


@mark.unit
def test_file_open_over_sftp(reader_lib: Path, fake_sftp: tuple) -> None:
    """A path found nowhere here is streamed from the client host, and no copy is kept."""
    files, log = fake_sftp
    remote_path = f'/node/lib/task/89/ab/{TASK_ID}.out'
    files[remote_path] = b'\xff\x00remote\n' * 10_000
    with output_io.open(remote_path, host='node7') as stream:
        assert stream.read() == b'\xff\x00remote\n' * 10_000
    assert log == [('open', 'node7'), ('file', remote_path), ('close', 'node7')]
    assert not reader_lib.exists()


@mark.unit
def test_file_open_url_with_host(fake_sftp: tuple) -> None:
    """A `file://host/path` locator is read from that host, whatever the client host."""
    files, log = fake_sftp
    files['/data/a b.out'] = b'there\n'
    with output_io.open('file://node9/data/a%20b.out', host=HOSTNAME) as stream:
        assert stream.read() == b'there\n'
    assert log[0] == ('open', 'node9')


@mark.unit
def test_file_open_missing(reader_lib: Path, fake_sftp: tuple) -> None:
    """A file missing here, from a task that ran here (or on no recorded host), is not found."""
    for host in (HOSTNAME, None):
        with pytest.raises(FileNotFoundError, match=f'Output not found: /gone/{TASK_ID}.out'):
            output_io.open(f'/gone/{TASK_ID}.out', host=host)
    assert fake_sftp[1] == []
    files, log = fake_sftp
    with pytest.raises(FileNotFoundError):
        output_io.open(f'/gone/{TASK_ID}.out', host='node7')
    assert log[-1] == ('close', 'node7')  # The connection is closed when the file is missing there


@mark.unit
def test_file_exists_and_delete(tmp_path: Path) -> None:
    """`exists` and `delete` act on a local file; deleting one already gone is not an error."""
    path = spooled(tmp_path)
    assert output_io.exists(path) and output_io.exists(f'file://{path}')
    output_io.delete(path)
    assert not output_io.exists(path) and not Path(path).exists()
    output_io.delete(path)
    with pytest.raises(ValueError, match='another host'):
        output_io.delete('file://node7/x.out')


@mark.unit
@mark.parametrize('template', ['/scratch/out', '/scratch/{group}/', 'file:///scratch/out', 'file://localhost/out/'])
def test_check_template_accepts(template: str) -> None:
    assert output_io.check_template(template) == template


@mark.unit
@mark.parametrize('template', [None, ''])
def test_check_template_unset(template: Optional[str]) -> None:
    assert output_io.check_template(template) is None


@mark.unit
@mark.parametrize('template, error, message', [
    ('scratch/out', ValueError, 'must begin with a scheme'),
    ('{group}/out', ValueError, 'must begin with a scheme'),
    ('ftp://host/out', output_io.UnknownScheme, 'No backend for scheme "ftp://"'),
    ('file://node7/out', ValueError, 'must be on this host'),
])
def test_check_template_refuses(template: str, error: type, message: str) -> None:
    with pytest.raises(error, match=message):
        output_io.check_template(template)


def output_config(value: object = None) -> Configuration:
    """Configuration whose `task.output` comes from the environment, as `HYPERSHELL_TASK_OUTPUT` gives it."""
    env = {} if value is None else {'task': {'output': value}}
    return Configuration(default={'task': {'output': '<none>'}}, env=env)


@mark.unit
def test_configured_destination() -> None:
    """`task.output` unset or empty is no destination; a usable one is returned as written."""
    assert output_io.configured_destination(output_config()) is None
    assert output_io.configured_destination(output_config('')) is None
    assert output_io.configured_destination(output_config('/scratch/{group}/')) == '/scratch/{group}/'
    assert output_io.configured_destination(output_config('file:///scratch')) == 'file:///scratch'


@mark.unit
def test_configured_destination_variants(monkeypatch: pytest.MonkeyPatch) -> None:
    """`task.output_env` and `task.output_eval` resolve as for any setting; a refusal names the form given."""
    from cmdkit.config import ConfigurationError
    default = {'task': {'output': '<none>'}}
    monkeypatch.setenv('CAMPAIGN_OUTPUT', 's3://bkt/run/')
    given = Configuration(default=default, env={'task': {'output_env': 'CAMPAIGN_OUTPUT'}})
    assert output_io.configured_destination(given) == 's3://bkt/run/'
    given = Configuration(default=default, env={'task': {'output_eval': 'echo file:///scratch/run'}})
    assert output_io.configured_destination(given) == 'file:///scratch/run'
    monkeypatch.setenv('CAMPAIGN_OUTPUT', 'ftp://nope/')
    given = Configuration(default=default, env={'task': {'output_env': 'CAMPAIGN_OUTPUT'}})
    with pytest.raises(ConfigurationError, match=r'^Bad task.output destination \(from: HYPERSHELL_TASK_OUTPUT_ENV\)'):
        output_io.configured_destination(given)
    monkeypatch.delenv('CAMPAIGN_OUTPUT')
    with pytest.raises(ConfigurationError, match=r'^task.output_env names CAMPAIGN_OUTPUT, which is not set'):
        output_io.configured_destination(given)


@mark.unit
def test_configured_destination_two_forms(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two forms of `task.output` in one place are refused with cmdkit's own words, naming the place."""
    from cmdkit.config import ConfigurationError
    given = Configuration(default={'task': {'output': '<none>'}},
                          env={'task': {'output': 'file:///a/', 'output_env': 'CAMPAIGN_OUTPUT'}})
    with pytest.raises(ConfigurationError, match=r"^task.output could not be resolved: 'output' has more than one "
                                                 r"variant \(from: HYPERSHELL_TASK_OUTPUT"):
        output_io.configured_destination(given)


@mark.unit
def test_configured_destination_hides_command_output() -> None:
    """A failing `task.output_eval` is named by the error's type only, never its text (a command's output)."""
    from cmdkit.config import ConfigurationError
    given = Configuration(default={'task': {'output': '<none>'}},
                          env={'task': {'output_eval': 'echo secret-text >&2; exit 3'}})
    with pytest.raises(ConfigurationError) as caught:
        output_io.configured_destination(given)
    assert 'secret-text' not in str(caught.value)
    assert str(caught.value).startswith('task.output could not be resolved: ')


@mark.unit
@mark.parametrize('value, message', [
    ('/scratch/{group}/', None),
    ('file:///scratch/', None),
    ('scratch/out', 'Bad -o/--output destination: .*must begin with a scheme'),
    ('ftp://nope/', 'Bad -o/--output destination: No backend for scheme "ftp://"'),
    ('', 'Expected a destination for -o/--output with --capture'),
    ('  ', 'Expected a destination for -o/--output with --capture'),
])
def test_option_destination(value: str, message: Optional[str]) -> None:
    """A destination given on the command line is returned as written, or refused as a usage error naming the option."""
    from cmdkit.cli import ArgumentError
    if message is None:
        assert output_io.option_destination(value) == value
    else:
        with pytest.raises(ArgumentError, match=message):
            output_io.option_destination(value)


@mark.unit
@mark.parametrize('value, message', [
    ('ftp://nope/', 'No backend for scheme "ftp://"'),
    ('scratch/out', 'must begin with a scheme'),
    ('file://node7/out', 'must be on this host'),
    (42, 'must begin with a scheme'),
])
def test_configured_destination_refused(value: object, message: str) -> None:
    """A destination that cannot be used is a configuration error naming where it came from."""
    from cmdkit.config import ConfigurationError
    with pytest.raises(ConfigurationError, match=rf'^Bad task.output destination \(from: HYPERSHELL_TASK_OUTPUT\): .*{message}'):
        output_io.configured_destination(output_config(value))
