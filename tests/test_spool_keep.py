# SPDX-FileCopyrightText: 2026 Geoffrey Lentner
# SPDX-License-Identifier: Apache-2.0

"""Spool retention (`task.spool_keep`): a client removes a spool file only once its stored copy is recorded."""


# Type annotations
from __future__ import annotations
from typing import Dict, List, Optional, Tuple

# Standard libs
import os
import json
import logging
from pathlib import Path
from queue import Queue
from subprocess import run, PIPE

# External libs
import pytest
from pytest import mark
from cmdkit.app import exit_status
from cmdkit.config import Configuration, Namespace

# Internal libs
from tests import main, create_taskfile
from hypershell.core import io as output_io
from hypershell.core.io import SpoolKeeper


def stored_task(tmp_path: Path, n: int, exts: Tuple[str, ...] = ('out', 'err')) -> Tuple[str, List[Tuple[str, str]]]:
    """A task id and its (spool, stored copy) pairs, both files written."""
    task_id = f'00000000-0000-4000-8000-0000000000{n:02x}'
    pairs = []
    for ext in exts:
        spool = output_io.spool_path(task_id, ext, root=str(tmp_path / 'spool'))
        with output_io.open_spool(spool, mode='wb') as stream:
            stream.write(b'\xff')
        locator = output_io.put(spool, str(tmp_path / 'out'), f'{task_id}.{ext}')
        assert locator != spool and Path(locator).exists()
        pairs.append((spool, locator))
    return task_id, pairs


def run_keeper(keep: int, reports: List[Tuple[str, object]]) -> SpoolKeeper:
    """Run a keeper over `reports` (('pushed', (id, pairs)) or ('recorded', ids)) to its finish."""
    keeper = SpoolKeeper(keep)
    keeper.start()
    for kind, data in reports:
        if kind == 'pushed':
            keeper.pushed(*data)
        else:
            keeper.recorded(data)
    keeper.finish()
    keeper.join(timeout=30)
    assert not keeper.is_alive()
    return keeper


def spools_left(tasks: Dict[str, List[Tuple[str, str]]]) -> Dict[str, bool]:
    """Whether each task's spool files are all still there (they are removed together or not at all)."""
    left = {}
    for task_id, pairs in tasks.items():
        present = {Path(spool).exists() for spool, _ in pairs}
        assert len(present) == 1, task_id
        left[task_id] = present.pop()
    return left


@mark.unit
@mark.parametrize('keep, kept', [(0, []), (1, [4]), (2, [3, 4]), (5, [0, 1, 2, 3, 4])])
def test_keep_newest_recorded(tmp_path: Path, keep: int, kept: List[int]) -> None:
    """The keeper keeps the spool files of the newest `keep` recorded tasks and removes older ones; every
    stored copy stays."""
    tasks = dict(stored_task(tmp_path, n) for n in range(5))
    ids = list(tasks)
    reports = [('pushed', (task_id, pairs)) for task_id, pairs in tasks.items()]
    reports += [('recorded', ids[:2]), ('recorded', ids[2:])]
    keeper = run_keeper(keep, reports)
    assert spools_left(tasks) == {task_id: n in kept for n, task_id in enumerate(ids)}
    assert keeper.removed == 2 * (5 - len(kept))
    assert all(Path(locator).exists() for pairs in tasks.values() for _, locator in pairs)


@mark.unit
def test_never_removes_unrecorded(tmp_path: Path) -> None:
    """A task pushed but never recorded keeps its spool files, whatever the count."""
    tasks = dict(stored_task(tmp_path, n) for n in range(3))
    ids = list(tasks)
    reports = [('pushed', (task_id, pairs)) for task_id, pairs in tasks.items()] + [('recorded', ids[:1])]
    run_keeper(0, reports)
    assert spools_left(tasks) == {ids[0]: False, ids[1]: True, ids[2]: True}


@mark.unit
def test_never_removes_identity(tmp_path: Path) -> None:
    """A spool file that is its own stored copy (no destination elsewhere) is never reported nor removed."""
    task_id = '00000000-0000-4000-8000-0000000000aa'
    spool = output_io.spool_path(task_id, 'out', root=str(tmp_path / 'spool'))
    with output_io.open_spool(spool) as stream:
        stream.write('kept')
    assert output_io.put(spool, str(tmp_path / 'spool'), f'{task_id}.out') == spool
    keeper = run_keeper(0, [('pushed', (task_id, [(spool, spool)])), ('recorded', [task_id])])
    assert Path(spool).exists() and keeper.removed == 0 and not keeper.pending


@mark.unit
def test_never_removes_without_copy(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """A spool file whose stored copy is gone when its turn comes is kept, with a warning."""
    caplog.set_level(logging.WARNING, logger='hypershell')
    task_id, pairs = stored_task(tmp_path, 1)
    Path(pairs[0][1]).unlink()
    keeper = run_keeper(0, [('pushed', (task_id, pairs)), ('recorded', [task_id])])
    assert Path(pairs[0][0]).exists() and not Path(pairs[1][0]).exists()
    assert keeper.removed == 1
    assert any('Spool file kept: no stored copy' in record.getMessage() for record in caplog.records)


@mark.unit
def test_copy_check_failure_keeps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                  caplog: pytest.LogCaptureFixture) -> None:
    """A stored copy that cannot be checked (the store out of reach) keeps the spool file; the keeper goes on."""
    caplog.set_level(logging.WARNING, logger='hypershell')
    task_id, pairs = stored_task(tmp_path, 1)

    def unreachable(locator: str) -> bool:
        raise RuntimeError('store out of\nreach')

    monkeypatch.setattr(output_io, 'exists', unreachable)
    keeper = run_keeper(0, [('pushed', (task_id, pairs)), ('recorded', [task_id])])
    assert all(Path(spool).exists() for spool, _ in pairs) and keeper.removed == 0
    assert any('Spool file kept: RuntimeError: store out of reach' in record.getMessage() for record in caplog.records)


@mark.unit
def test_stop_halts_without_draining(tmp_path: Path) -> None:
    """`stop` ends the keeper at once; what it has not handled stays in the spool."""
    keeper = SpoolKeeper(0)
    keeper.start()
    keeper.stop(wait=True, timeout=10)
    assert not keeper.is_alive()
    task_id, pairs = stored_task(tmp_path, 1)
    keeper.pushed(task_id, pairs)
    keeper.recorded([task_id])
    assert all(Path(spool).exists() for spool, _ in pairs)


@mark.unit
def test_negative_keep_refused() -> None:
    """A keeper is never built with a negative count."""
    with pytest.raises(ValueError):
        SpoolKeeper(-1)


@mark.unit
@mark.parametrize('value, expected', [(None, None), ('<none>', None), (0, 0), (3, 3)])
def test_configured_spool_keep(value: object, expected: Optional[int]) -> None:
    """`task.spool_keep` unset (or `<none>`) is None, so every spool file is kept; a count reads as given."""
    task = {} if value is None else {'spool_keep': value}
    base = Configuration(default=Namespace({'task': task}))
    assert output_io.configured_spool_keep(base) == expected


@mark.unit
def test_configured_spool_keep_variants(monkeypatch: pytest.MonkeyPatch) -> None:
    """`task.spool_keep_env` and `task.spool_keep_eval` resolve as for any setting."""
    monkeypatch.setenv('CAMPAIGN_KEEP', '2')
    default = Namespace({'task': {'spool_keep': '<none>'}})
    for task in ({'spool_keep_env': 'CAMPAIGN_KEEP'}, {'spool_keep_eval': 'echo 2'}):
        base = Configuration(default=default, env=Namespace({'task': task}))
        assert output_io.configured_spool_keep(base) == 2


class Recorder:
    """Stands in for a keeper, noting what it is told."""

    def __init__(self) -> None:
        self.pushes: List[Tuple[str, List[Tuple[str, str]]]] = []
        self.records: List[List[str]] = []

    def pushed(self, task_id: str, pairs: List[Tuple[str, str]]) -> None:
        self.pushes.append((task_id, list(pairs)))

    def recorded(self, task_ids: object) -> None:
        self.records.append(list(task_ids))


@mark.unit
def test_executor_reports_stored_files(tmp_path: Path) -> None:
    """The executor reports each file stored elsewhere, with its locator; a store to the spool itself, or
    a failed store, is not reported."""
    from hypershell.client import TaskExecutor, TaskState
    from hypershell.data.model import Task
    recorder = Recorder()
    executor = TaskExecutor(id=1, inbound=Queue(), outbound=Queue(), keeper=recorder)  # noqa: a stand-in
    spool_root = tmp_path / 'spool'
    (tmp_path / 'blocked').write_text('a file, not a directory')
    for destination, expected in [(str(tmp_path / 'out'), 3), (str(spool_root), 0), (str(tmp_path / 'blocked'), 0)]:
        task = Task.new(args='echo')
        for column, ext in [('outpath', 'out'), ('errpath', 'err'), ('csvpath', 'csv')]:
            spool = output_io.spool_path(task.id, ext, root=str(spool_root))
            with output_io.open_spool(spool) as stream:
                stream.write(ext)
            setattr(task, column, spool)
        executor.task, executor.destination = task, destination
        assert executor.put_output() is TaskState.WAIT_RATE
        reported = [pairs for task_id, pairs in recorder.pushes if task_id == task.id]
        if not expected:
            assert reported == [], destination
            continue
        assert len(reported) == 1 and len(reported[0]) == expected
        for spool, locator in reported[0]:
            assert Path(spool).exists() and locator in (task.outpath, task.errpath, task.csvpath)


class CompletedQueue:
    """A server's completed-task queue that refuses the first `refuse` bundles as full."""

    def __init__(self, refuse: int = 0) -> None:
        self.refuse = refuse
        self.bundles: List[bytes] = []

    def put(self, bundle: bytes, timeout: Optional[float] = None) -> None:
        from queue import Full
        if self.refuse:
            self.refuse -= 1
            raise Full()
        self.bundles.append(bundle)


@mark.unit
def test_collector_records_after_hand_over() -> None:
    """The collector reports a bundle's tasks to the keeper only once the server's queue took it."""
    from hypershell.client import ClientCollector, CollectorState
    from hypershell.data.model import Task
    recorder = Recorder()
    queue = Namespace({'completed': CompletedQueue(refuse=1)})
    collector = ClientCollector(queue=queue, local=Queue(), keeper=recorder)  # noqa: stand-ins
    collector.tasks = [Task.new(args='a'), Task.new(args='b')]
    ids = [task.id for task in collector.tasks]
    collector.pack_bundle()
    assert collector.put_remote() is CollectorState.PUT_REMOTE  # Full: nothing handed over
    assert recorder.records == []
    assert collector.put_remote() is CollectorState.GET_LOCAL
    assert recorder.records == [ids]
    assert len(queue.completed.bundles) == 1


def site_lib(site: Path) -> Path:
    """The site's library folder, as `hs` resolves it under `HYPERSHELL_SITE` on this platform."""
    import sys
    proc = run([sys.executable, '-c', 'from hypershell.core.platform import default_path; print(default_path.lib)'],
               stdout=PIPE, stderr=PIPE, text=True, check=True)
    return Path(proc.stdout.strip())


def spool_files(site: Path) -> List[Path]:
    """Every file in the site's spool."""
    return [path for path in (site_lib(site) / 'task').rglob('*') if path.is_file()]


def kept_run(site: Path, count: int, keep: Optional[str], output: Optional[str] = 'out') -> Tuple[int, str, List[dict]]:
    """Run `count` tasks under `hs cluster --capture --monitor` with the given destination and keep count."""
    taskfile = create_taskfile(site, [f'echo task-{n}' for n in range(count)])
    env = {**os.environ, 'HYPERSHELL_LOGGING_LEVEL': 'WARNING'}
    if output:
        env['HYPERSHELL_TASK_OUTPUT'] = f'file://{site}/{output}/'
    if keep is not None:
        env['HYPERSHELL_TASK_SPOOL_KEEP'] = keep
    proc = run(['hs', 'cluster', str(taskfile), '-N2', '-b', '3', '--capture', '--monitor'],
               stdout=PIPE, stderr=PIPE, env=env, timeout=120, text=True)
    if proc.returncode != exit_status.success:
        return proc.returncode, proc.stderr, []
    rc, stdout, stderr = main(['hs', 'list', 'id', 'outpath', 'errpath', 'csvpath', '--format', 'json'])
    assert rc == exit_status.success, stderr
    return proc.returncode, proc.stderr, json.loads(stdout)


@mark.integration
@mark.parametrize('keep, left', [(None, 10), ('0', 0), ('2', 2)])
def test_cluster_spool_keep(temp_site: Path, keep: Optional[str], left: int) -> None:
    """Under a `file://` destination the spool keeps every task's files by default, none with 0, and the
    newest N with N; every stored copy stays and `hs info` reads it."""
    rc, stderr, rows = kept_run(temp_site, 10, keep)
    assert rc == exit_status.success, stderr
    assert len(rows) == 10
    assert len(spool_files(temp_site)) == 3 * left
    for row in rows:
        for column in ('outpath', 'errpath', 'csvpath'):
            assert row[column].startswith(f'{temp_site}/out/') and Path(row[column]).is_file()
    row = rows[0]
    rc, stdout, stderr = main(['hs', 'info', row['id'], '--stdout'])
    assert rc == exit_status.success and stdout.startswith('task-'), stderr


@mark.integration
def test_no_destination_keeps_spool(temp_site: Path) -> None:
    """Without a destination the spool is the only copy: a keep count removes nothing."""
    rc, stderr, rows = kept_run(temp_site, 4, '0', output=None)
    assert rc == exit_status.success, stderr
    assert len(spool_files(temp_site)) == 3 * 4
    assert all(Path(row['outpath']).is_file() for row in rows)


@mark.integration
def test_negative_keep_refused_at_load(temp_site: Path) -> None:
    """A negative `task.spool_keep` stops the command before it starts (exit status 3), naming the key."""
    rc, stderr, _ = kept_run(temp_site, 1, '-1')
    assert rc == exit_status.bad_config
    assert 'task.spool_keep' in stderr and 'Traceback' not in stderr
