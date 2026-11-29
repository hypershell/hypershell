# SPDX-FileCopyrightText: 2026 Geoffrey Lentner
# SPDX-License-Identifier: Apache-2.0

"""Captured task output (`--capture`, `--monitor`): spooled sharded, read back from the row with `hs info` and `hs run`."""


# Type annotations
from __future__ import annotations
from typing import Dict, List, Tuple

# Standard libs
import os
import sys
import json
import time
from pathlib import Path
from subprocess import run, Popen, PIPE, DEVNULL

# External libs
import pytest
from pytest import mark
from cmdkit.app import exit_status

# Internal libs
from tests import main, create_taskfile
from hypershell.core import io as output_io


# Each task writes bytes that are not UTF-8 (and a NUL) to both streams.
TASKS: Dict[str, int] = {f"printf '\\377\\000out-{n}\\n'; printf '\\376err-{n}\\n' >&2": n for n in range(3)}


def out_bytes(n: int) -> bytes:
    return b'\xff\x00out-%d\n' % n


def err_bytes(n: int) -> bytes:
    return b'\xfeerr-%d\n' % n


def quiet_env() -> Dict[str, str]:
    """This process's environment with logging limited to warnings, so <stderr> holds only task output."""
    return {**os.environ, 'HYPERSHELL_LOGGING_LEVEL': 'WARNING'}


def raw(argv: List[str], timeout: float = 120) -> Tuple[int, bytes, bytes]:
    """Run `argv`; its exit status and its output streams as bytes."""
    proc = run(argv, stdout=PIPE, stderr=PIPE, stdin=DEVNULL, env=quiet_env(), timeout=timeout)
    return proc.returncode, proc.stdout, proc.stderr


def list_rows() -> List[Dict[str, object]]:
    """Every task's id, arguments, exit status, client host and capture paths, from `hs list`."""
    rc, stdout, stderr = main(['hs', 'list', 'id', 'args', 'exit_status', 'client_host',
                               'outpath', 'errpath', 'csvpath', '--format', 'json'])
    assert rc == exit_status.success, stderr
    return json.loads(stdout)


def site_lib(site: Path) -> Path:
    """The site's library folder, as `hs` resolves it under `HYPERSHELL_SITE` on this platform."""
    proc = run([sys.executable, '-c', 'from hypershell.core.platform import default_path; print(default_path.lib)'],
               stdout=PIPE, stderr=PIPE, env=quiet_env(), text=True, check=True)
    lib = Path(proc.stdout.strip())
    assert lib.is_relative_to(Path(site))
    return lib


@mark.integration
def test_capture_sharded_and_read_back(temp_site: Path) -> None:
    """`hs cluster --capture --monitor` spools each task's files into its shard, the row records the spool
    paths, and `hs info --stdout/--stderr/--perf` reads them back byte for byte from another process."""
    taskfile = create_taskfile(temp_site, list(TASKS))
    rc, _, stderr = main(['hs', 'cluster', str(taskfile), '-N2', '--capture', '--monitor'])
    assert rc == exit_status.success, stderr
    rows = list_rows()
    assert len(rows) == len(TASKS)
    for row in rows:
        n = TASKS[row['args']]
        assert row['exit_status'] == 0
        root = site_lib(temp_site) / 'task'
        for column, ext in [('outpath', 'out'), ('errpath', 'err'), ('csvpath', 'csv')]:
            assert row[column] == str(root.joinpath(*output_io.shard(row['id']), f'{row["id"]}.{ext}'))
            assert Path(row[column]).is_file()
        assert Path(row['outpath']).read_bytes() == out_bytes(n)
        assert raw(['hs', 'info', row['id'], '--stdout']) == (exit_status.success, out_bytes(n), b'')
        assert raw(['hs', 'info', row['id'], '--stderr']) == (exit_status.success, b'', err_bytes(n))
        rc, stdout, stderr = raw(['hs', 'info', row['id'], '--perf'])
        assert rc == exit_status.success and stdout.startswith(b'time,cores,memory\n'), stderr
    assert not list((site_lib(temp_site) / 'task').glob('*.*'))  # Nothing flat


@mark.integration
def test_no_capture_records_no_paths(temp_site: Path) -> None:
    """Without `--capture`, output goes to the cluster's own streams, nothing is spooled and the task
    records no paths."""
    taskfile = create_taskfile(temp_site, ['echo out-0'])
    rc, stdout, stderr = main(['hs', 'cluster', str(taskfile)])
    assert rc == exit_status.success, stderr
    assert stdout == 'out-0'
    row, = list_rows()
    assert row['outpath'] is None and row['errpath'] is None and row['csvpath'] is None
    assert not list((site_lib(temp_site) / 'task').rglob('*'))  # Nothing spooled: no file, no shard directory
    rc, _, stderr = main(['hs', 'info', row['id'], '--stdout'])
    assert rc == exit_status.runtime_error and 'unavailable' in stderr


@mark.integration
def test_task_writes_its_spool_path_without_capture(temp_site: Path) -> None:
    """Without `--capture`, a task may still write `$TASK_OUTPATH` itself: the variable names the flat path
    directly under `lib/task/`, as before 2.10, which exists; the task succeeds and the file is there."""
    taskfile = create_taskfile(temp_site, ['printf written > "$TASK_OUTPATH"'])
    rc, _, stderr = main(['hs', 'cluster', str(taskfile)])
    assert rc == exit_status.success, stderr
    row, = list_rows()
    assert row['exit_status'] == 0
    assert row['outpath'] is None  # Not captured: not recorded
    spool = site_lib(temp_site) / 'task'
    assert spool.joinpath(f'{row["id"]}.out').read_text() == 'written'
    assert [path.name for path in spool.iterdir()] == [f'{row["id"]}.out']  # No shard directory


@mark.integration
def test_task_paths_follow_what_is_captured(temp_site: Path) -> None:
    """Each `TASK_*PATH` names the sharded spool file when the client writes that file (`--capture` for the
    streams, `--monitor` for the metrics), else the flat path."""
    taskfile = create_taskfile(temp_site, ['echo "$TASK_OUTPATH $TASK_ERRPATH $TASK_CSVPATH" >&2'])
    rc, _, stderr = main(['hs', 'cluster', str(taskfile), '--monitor', '-e', str(Path(temp_site) / 'err.txt')])
    assert rc == exit_status.success, stderr
    row, = list_rows()
    spool, task_id = site_lib(temp_site) / 'task', row['id']
    outpath, errpath, csvpath = (Path(temp_site) / 'err.txt').read_text().split()
    assert (outpath, errpath) == (str(spool / f'{task_id}.out'), str(spool / f'{task_id}.err'))
    assert csvpath == row['csvpath'] == str(spool.joinpath(*output_io.shard(task_id), f'{task_id}.csv'))


def set_path(task_id: str, column: str, value: str) -> None:
    """Record `value` in the task's `column`, as a row written by an older release would hold it."""
    rc, _, stderr = main(['hs', 'update', task_id, column, value])
    assert rc == exit_status.success, stderr


@mark.integration
def test_flat_rows_read(temp_site: Path) -> None:
    """A row written before 2.10 holds a flat path: it is read where it is, else from the reader's own
    flat spool file of that name; a file found nowhere is a one-line error."""
    taskfile = create_taskfile(temp_site, ['echo kept'])
    assert main(['hs', 'cluster', str(taskfile), '--capture'])[0] == exit_status.success
    row, = list_rows()
    task_id = row['id']
    flat = site_lib(temp_site) / 'task' / f'{task_id}.out'
    flat.write_bytes(b'\xfaflat copy\n')
    elsewhere = Path(temp_site) / 'old-site' / 'lib' / 'task'
    elsewhere.mkdir(parents=True)
    (elsewhere / f'{task_id}.err').write_bytes(b'\xfbflat where it is\n')
    set_path(task_id, 'outpath', f'/no/such/site/lib/task/{task_id}.out')
    set_path(task_id, 'errpath', str(elsewhere / f'{task_id}.err'))
    assert raw(['hs', 'info', task_id, '--stdout']) == (exit_status.success, b'\xfaflat copy\n', b'')
    assert raw(['hs', 'info', task_id, '--stderr']) == (exit_status.success, b'', b'\xfbflat where it is\n')
    flat.unlink()
    rc, stdout, stderr = raw(['hs', 'info', task_id, '--stdout'])
    assert rc == exit_status.runtime_error and stdout == b''
    assert f'Output not found: /no/such/site/lib/task/{task_id}.out'.encode() in stderr
    assert b'Traceback' not in stderr


@mark.integration
def test_unknown_scheme_on_row(temp_site: Path) -> None:
    """A row naming a scheme this release has no backend for is a one-line error."""
    taskfile = create_taskfile(temp_site, ['echo kept'])
    assert main(['hs', 'cluster', str(taskfile), '--capture'])[0] == exit_status.success
    row, = list_rows()
    set_path(row['id'], 'outpath', f'tar://bundle/{row["id"]}.out')
    rc, _, stderr = raw(['hs', 'info', row['id'], '--stdout'])
    assert rc == exit_status.runtime_error
    assert b'No backend for scheme "tar://"' in stderr and b'Traceback' not in stderr


def wait_for_task(deadline: float = 60) -> str:
    """The id of the first task in the database, once there is one."""
    stop = time.monotonic() + deadline
    while time.monotonic() < stop:
        rc, stdout, _ = main(['hs', 'list', 'id', '--format', 'json'])
        if rc == exit_status.success and (rows := json.loads(stdout or '[]')):
            return rows[0]['id']
        time.sleep(0.2)
    pytest.fail('No task submitted')


@mark.integration
def test_run_prints_captured_bytes(temp_site: Path) -> None:
    """`hs run` prints the task's captured output and errors from the row, bytes unchanged."""
    assert main(['hs', 'initdb', '--yes'])[0] == exit_status.success
    command = "printf '\\377\\000run-out\\n'; printf '\\376run-err\\n' >&2"
    runner = Popen(['hs', 'run', '-n', '1', '--', command], stdout=PIPE, stderr=PIPE, stdin=DEVNULL,
                   env=quiet_env(), start_new_session=True)
    try:
        wait_for_task()
        empty = create_taskfile(temp_site, [], filename='empty.in')
        rc, _, stderr = main(['hs', 'cluster', str(empty), '--capture'])
        assert rc == exit_status.success, stderr
        stdout, stderr = runner.communicate(timeout=60)
    finally:
        if runner.poll() is None:
            runner.kill()
            runner.communicate()
    assert runner.returncode == exit_status.success, stderr
    assert stdout == b'\xff\x00run-out\n'
    assert stderr == b'\xferun-err\n'


def new_executor(destination: str | None, slot_count: int = 1, **options) -> object:
    """A task executor (not started) with its queues."""
    from queue import Queue
    from hypershell.client import TaskExecutor
    return TaskExecutor(id=1, inbound=Queue(), outbound=Queue(), slot_count=slot_count,
                        destination=destination, **options)


def new_task(args: str = 'echo hello', **fields) -> object:
    """A task as a client receives it."""
    from hypershell.data.model import Task
    task = Task.new(args=args)
    for name, value in fields.items():
        setattr(task, name, value)
    return task


@mark.unit
def test_destination_expansion() -> None:
    """The destination expands per task, with the task's fields and the executor slot as named fields."""
    from hypershell.client import TaskState
    executor = new_executor('/out/{group}/{attempt}/{client_host}/{slot}-{slot_count}/{id}/{/}/{= x =}',
                            slot_count=3)
    executor.task = new_task('data/file.txt', group=7, attempt=2)
    assert executor.create_task() is TaskState.START_TASK
    host, task_id = executor.task.client_host, executor.task.id
    assert executor.destination == f'/out/7/2/{host}/0-3/{task_id}/file.txt/data/file.txt'


@mark.unit
@mark.parametrize('destination', ['/out/{nope}/', '{= "ftp://out/" =}', '{= "" =}', '{= "relative/out" =}',
                                  'file://{= "node7" =}/out'])
def test_destination_expansion_failure_keeps_spool(destination: str, caplog: pytest.LogCaptureFixture) -> None:
    """A destination that fails to expand, or no longer names a usable place, leaves the task to run with its
    output in the spool."""
    import logging
    from hypershell.client import TaskState
    caplog.set_level(logging.ERROR, logger='hypershell')
    executor = new_executor(destination)
    executor.task = new_task()
    assert executor.create_task() is TaskState.START_TASK
    assert executor.destination is None
    assert executor.task.exit_status is None
    assert any('Output destination expansion failed' in record.getMessage() for record in caplog.records)


def spool_files(task: object, root: Path, columns: Tuple[str, ...] = ('outpath', 'errpath', 'csvpath')) -> Dict[str, Path]:
    """Write a spool file for each of `columns` and record it on `task`; returns them by column."""
    paths = {}
    for column, ext in [('outpath', 'out'), ('errpath', 'err'), ('csvpath', 'csv')]:
        if column in columns:
            paths[column] = Path(output_io.spool_path(task.id, ext, root=str(root)))
            with output_io.open_spool(str(paths[column]), mode='wb') as stream:
                stream.write(f'{ext}\n'.encode() + b'\xff')
            setattr(task, column, str(paths[column]))
    return paths


@mark.unit
def test_put_output(tmp_path: Path) -> None:
    """Each spooled file is stored at the destination and the task records where; the spool stays."""
    from hypershell.client import TaskState
    executor = new_executor(None)
    task = new_task(exit_status=0)
    spools = spool_files(task, tmp_path / 'spool', columns=('outpath', 'errpath'))
    executor.task, executor.destination = task, f'file://{tmp_path}/out'
    assert executor.put_output() is TaskState.WAIT_RATE
    shard = output_io.shard(task.id)
    assert task.outpath == str(tmp_path.joinpath('out', *shard, f'{task.id}.out'))
    assert task.errpath == str(tmp_path.joinpath('out', *shard, f'{task.id}.err'))
    assert task.csvpath is None
    assert Path(task.outpath).read_bytes() == b'out\n\xff'
    assert all(path.exists() for path in spools.values())
    assert task.exit_status == 0


@mark.unit
def test_put_output_failure_keeps_spool(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """A file that cannot be stored keeps its spool path on the task, and the exit status is the task's own."""
    import logging
    from hypershell.client import TaskState
    caplog.set_level(logging.ERROR, logger='hypershell')
    blocked = tmp_path / 'blocked'
    blocked.write_text('a file, not a directory')
    executor = new_executor(None)
    task = new_task(exit_status=3)
    spools = spool_files(task, tmp_path / 'spool')
    executor.task, executor.destination = task, str(blocked)
    assert executor.put_output() is TaskState.WAIT_RATE
    assert {column: getattr(task, column) for column in spools} == {column: str(path) for column, path in spools.items()}
    assert task.exit_status == 3
    failures = [record.getMessage() for record in caplog.records if 'Output push failed' in record.getMessage()]
    assert len(failures) == 3 and all(str(blocked) in message for message in failures)


def run_executor(tasks: List[object], **options) -> List[object]:
    """Run one executor thread over `tasks` to completion; return the tasks it put out."""
    from queue import Queue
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


@mark.unit
def test_executor_pushes_after_exit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An executor with a destination runs each task, then stores its files there; early-exit tasks are not pushed."""
    from datetime import datetime
    from cmdkit.config import Namespace
    from hypershell.data.model import TASK_RESOURCE_ERROR
    monkeypatch.setattr(output_io, 'default_path', Namespace({**output_io.default_path, 'lib': str(tmp_path / 'lib')}))
    now = datetime.now().astimezone()
    tasks = [new_task("printf '\\377one'; exit 4", submit_time=now), new_task('echo never', submit_time=now, cores=10**6)]
    done = run_executor(tasks, capture=True, monitor=True, destination=f'{tmp_path}/out/{{attempt}}')
    assert [task.exit_status for task in done] == [4, TASK_RESOURCE_ERROR]
    ran, refused = done
    for column, ext in [('outpath', 'out'), ('errpath', 'err'), ('csvpath', 'csv')]:
        assert getattr(ran, column) == str(tmp_path.joinpath('out', '1', *output_io.shard(ran.id), f'{ran.id}.{ext}'))
        assert Path(output_io.spool_path(ran.id, ext)).exists()  # The spool is kept
        assert getattr(refused, column) is None
    assert Path(ran.outpath).read_bytes() == b'\xffone'


def configured_run(temp_site: Path, output: str, *options: str, tasks: List[str] = None) -> List[Dict[str, object]]:
    """Run `hs cluster --capture --monitor` with `task.output` given by its variable; returns the rows."""
    taskfile = create_taskfile(temp_site, tasks or list(TASKS))
    env = {**os.environ, 'HYPERSHELL_TASK_OUTPUT': output}
    proc = run(['hs', 'cluster', str(taskfile), '-N2', '--capture', '--monitor', *options],
               stdout=PIPE, stderr=PIPE, env=env, timeout=120)
    assert proc.returncode == exit_status.success, proc.stderr.decode()
    return list_rows()


@mark.integration
def test_output_to_file_destination(temp_site: Path) -> None:
    """With `task.output` a `file://` template, each task's files are stored sharded under its expansion, the row
    holds those paths, the spool is kept, and `hs info` reads the stored copies byte for byte."""
    out = Path(temp_site) / 'out'
    rows = configured_run(temp_site, f'file://{out}/{{group}}/')
    spool = site_lib(temp_site) / 'task'
    for row in rows:
        n = TASKS[row['args']]
        for column, ext in [('outpath', 'out'), ('errpath', 'err'), ('csvpath', 'csv')]:
            assert row[column] == str(out.joinpath('0', *output_io.shard(row['id']), f'{row["id"]}.{ext}'))
            assert spool.joinpath(*output_io.shard(row['id']), f'{row["id"]}.{ext}').is_file()
        assert raw(['hs', 'info', row['id'], '--stdout']) == (exit_status.success, out_bytes(n), b'')
        assert raw(['hs', 'info', row['id'], '--stderr']) == (exit_status.success, b'', err_bytes(n))
        spool.joinpath(*output_io.shard(row['id']), f'{row["id"]}.out').unlink()  # Read from the copy alone
        assert raw(['hs', 'info', row['id'], '--stdout']) == (exit_status.success, out_bytes(n), b'')


@mark.integration
@mark.parametrize('form', ['output_env', 'output_eval'])
def test_output_by_variable_or_command(temp_site: Path, form: str) -> None:
    """`task.output_env` and `task.output_eval` give the destination as `task.output` does."""
    out = Path(temp_site) / 'out'
    destination = f'file://{out}/'
    taskfile = create_taskfile(temp_site, list(TASKS))
    given = {'output_env': {'HYPERSHELL_TASK_OUTPUT_ENV': 'CAMPAIGN_OUTPUT', 'CAMPAIGN_OUTPUT': destination},
             'output_eval': {'HYPERSHELL_TASK_OUTPUT_EVAL': f'echo {destination}'}}[form]
    proc = run(['hs', 'cluster', str(taskfile), '-N2', '--capture'], stdout=PIPE, stderr=PIPE,
               env={**os.environ, **given}, timeout=120)
    assert proc.returncode == exit_status.success, proc.stderr.decode()
    for row in list_rows():
        assert row['outpath'] == str(out.joinpath(*output_io.shard(row['id']), f'{row["id"]}.out'))
        assert Path(row['outpath']).read_bytes() == out_bytes(TASKS[row['args']])


@mark.integration
def test_output_to_spool_is_identity(temp_site: Path) -> None:
    """A destination that is the spool itself stores nothing more: each row holds its spool path."""
    spool = site_lib(temp_site) / 'task'
    for row in configured_run(temp_site, str(spool)):
        assert row['outpath'] == str(spool.joinpath(*output_io.shard(row['id']), f'{row["id"]}.out'))
    assert len([path for path in spool.rglob('*') if path.is_file()]) == 3 * len(TASKS)


@mark.integration
def test_output_expansion_failure_keeps_spool(temp_site: Path) -> None:
    """A destination that fails to expand for a task leaves that task's spool path on its row; the task succeeds."""
    rows = configured_run(temp_site, f'file://{temp_site}/out/{{nope}}/')
    spool = site_lib(temp_site) / 'task'
    for row in rows:
        assert row['exit_status'] == 0
        assert row['outpath'] == str(spool.joinpath(*output_io.shard(row['id']), f'{row["id"]}.out'))
    assert not (Path(temp_site) / 'out').exists()


@mark.integration
@mark.parametrize('value', ['ftp://nowhere/', 'relative/out', 'file://node7/out'])
def test_bad_destination_refused(temp_site: Path, value: str) -> None:
    """A destination that cannot be used stops `hs cluster` and `hs client` before any task is submitted or run,
    with or without `--capture` (a configured destination turns capture on); only the merged output streams
    (`-o` or `-e` without `--capture`) leave it unread."""
    env = {**os.environ, 'HYPERSHELL_TASK_OUTPUT': value}
    taskfile = create_taskfile(temp_site, ['echo never'])
    for argv in (['hs', 'cluster', str(taskfile), '--capture'], ['hs', 'cluster', str(taskfile), '--monitor'],
                 ['hs', 'cluster', str(taskfile)], ['hs', 'cluster', str(taskfile), '--launcher', 'srun'],
                 ['hs', 'cluster', str(taskfile), '--capture', '--launcher', 'srun'],
                 ['hs', 'client', '--capture', '-T', '1', '--no-tls'], ['hs', 'client', '-T', '1', '--no-tls']):
        proc = run(argv, stdout=PIPE, stderr=PIPE, env=env, timeout=60)
        assert proc.returncode == exit_status.bad_config, proc.stderr.decode()
        assert b'Bad task.output destination (from: HYPERSHELL_TASK_OUTPUT)' in proc.stderr
        assert b'Traceback' not in proc.stderr
    assert main(['hs', 'list', '--count'])[1] == '0'  # Refused before submitting
    merged = Path(temp_site) / 'merged.txt'
    proc = run(['hs', 'cluster', str(taskfile), '-o', str(merged)], stdout=PIPE, stderr=PIPE, env=env, timeout=60)
    assert proc.returncode == exit_status.success, proc.stderr.decode()  # The merged stream: never read
    assert merged.read_text() == 'never\n'


@mark.integration
def test_output_option_wins(temp_site: Path) -> None:
    """`hs cluster --capture -o DEST` stores each task's files under DEST, and `task.output` is not read: here it
    names a variable that is not set, which reading would refuse."""
    out = Path(temp_site) / 'opt'
    taskfile = create_taskfile(temp_site, list(TASKS))
    env = {**quiet_env(), 'HYPERSHELL_TASK_OUTPUT_ENV': 'UNSET_CAMPAIGN_OUTPUT'}
    env.pop('UNSET_CAMPAIGN_OUTPUT', None)
    proc = run(['hs', 'cluster', str(taskfile), '-N2', '--capture', '-o', f'file://{out}/{{group}}/'],
               stdout=PIPE, stderr=PIPE, env=env, timeout=120)
    assert proc.returncode == exit_status.success, proc.stderr.decode()
    assert proc.stdout == b''  # With --capture, -o is the destination, not the merged output stream
    for row in list_rows():
        assert row['outpath'] == str(out.joinpath('0', *output_io.shard(row['id']), f'{row["id"]}.out'))
        assert Path(row['outpath']).read_bytes() == out_bytes(TASKS[row['args']])


@mark.integration
@mark.parametrize('given', ['variable', 'implied', 'option'])
def test_launched_clients_take_the_destination(temp_site: Path, given: str) -> None:
    """Launched clients store under the destination the cluster hands them as `--capture -o`, while they still
    inherit the `task.output_env` form the cluster resolved (or, with -o, never read); a configured destination
    alone turns capture on."""
    out = Path(temp_site) / 'out'
    taskfile = create_taskfile(temp_site, list(TASKS))
    env = {**quiet_env(), 'HYPERSHELL_TASK_OUTPUT_ENV': 'CAMPAIGN_OUTPUT', 'CAMPAIGN_OUTPUT': f'file://{out}/'}
    options = {'variable': ['--capture'], 'implied': [], 'option': ['--capture', '-o', f'file://{out}/option/']}[given]
    proc = run(['hs', 'cluster', str(taskfile), '-N1', '--launcher=env', '-H', '127.0.0.1', *options],
               stdout=PIPE, stderr=PIPE, env=env, timeout=120)
    assert proc.returncode == exit_status.success, proc.stderr.decode()
    rows = list_rows()
    assert len(rows) == len(TASKS)
    base = out / 'option' if given == 'option' else out
    for row in rows:
        assert row['exit_status'] == 0
        assert row['outpath'] == str(base.joinpath(*output_io.shard(row['id']), f'{row["id"]}.out'))
        assert Path(row['outpath']).read_bytes() == out_bytes(TASKS[row['args']])


@mark.integration
@mark.parametrize('argv, message', [
    pytest.param(['--capture', '-o', 'relative/out'], 'Bad -o/--output destination', id='relative'),
    pytest.param(['--capture', '-o', 'ftp://nowhere/'], 'Bad -o/--output destination', id='scheme'),
    pytest.param(['--capture', '-o', 'ftp://nowhere/', '--launcher=srun'], 'Bad -o/--output destination',
                 id='scheme-launched'),
    pytest.param(['--capture', '-o', ''], 'Expected a destination for -o/--output', id='empty'),
    pytest.param(['--capture', '-e', 'errors.txt'], 'Cannot specify -c/--capture with -e/--error', id='errors'),
    pytest.param(['-o', 'merged.txt', '--launcher=srun'], 'Cannot specify -o/--output PATH with remote clients',
                 id='merged-remote'),
])
def test_output_option_refused(temp_site: Path, argv: List[str], message: str) -> None:
    """A destination given by -o that cannot be used, and the combinations still refused, stop `hs cluster` with
    a usage error naming the option before any task is submitted; `task.output` is not read."""
    taskfile = create_taskfile(temp_site, ['echo never'])
    env = {**os.environ, 'HYPERSHELL_TASK_OUTPUT': 'ftp://never-read/'}
    proc = run(['hs', 'cluster', str(taskfile), *argv], stdout=PIPE, stderr=PIPE, env=env, timeout=60, cwd=temp_site)
    assert proc.returncode == exit_status.bad_argument, proc.stderr.decode()
    assert message.encode() in proc.stderr and b'task.output' not in proc.stderr
    assert main(['hs', 'list', '--count'])[1] == '0'


@mark.integration
@mark.parametrize('argv, message', [
    pytest.param(['--capture', '-o', 'relative/out'], 'Bad -o/--output destination', id='relative'),
    pytest.param(['--capture', '-e', 'errors.txt'], 'Cannot specify --capture with --errors', id='errors'),
])
def test_client_output_option_refused(temp_site: Path, argv: List[str], message: str) -> None:
    """`hs client` refuses a destination given by -o that cannot be used, naming the option, before it connects."""
    env = {**os.environ, 'HYPERSHELL_TASK_OUTPUT': 'ftp://never-read/'}
    proc = run(['hs', 'client', '-T', '1', '--no-tls', *argv], stdout=PIPE, stderr=PIPE, env=env, timeout=60,
               cwd=temp_site)
    assert proc.returncode == exit_status.bad_argument, proc.stderr.decode()
    assert message.encode() in proc.stderr and b'Traceback' not in proc.stderr


def write_config(site: Path, text: str) -> Dict[str, str]:
    """Write a configuration file in the site; the environment that points at it."""
    path = Path(site) / 'config.toml'
    path.write_text(text)
    return {**quiet_env(), 'HYPERSHELL_CONFIG_FILE': str(path)}


@mark.integration
def test_configured_destination_turns_capture_on(temp_site: Path) -> None:
    """With only `task.output` in a configuration file, `hs cluster` captures to it, with no `--capture`."""
    out = Path(temp_site) / 'out'
    env = write_config(temp_site, f'[task]\noutput = "file://{out}/"\n')
    taskfile = create_taskfile(temp_site, list(TASKS))
    proc = run(['hs', 'cluster', str(taskfile), '-N2'], stdout=PIPE, stderr=PIPE, env=env, timeout=120)
    assert proc.returncode == exit_status.success, proc.stderr.decode()
    assert proc.stdout == b''  # Captured, not on the cluster's own stream
    rows = list_rows()
    assert len(rows) == len(TASKS)
    for row in rows:
        assert row['outpath'] == str(out.joinpath(*output_io.shard(row['id']), f'{row["id"]}.out'))
        assert Path(row['outpath']).read_bytes() == out_bytes(TASKS[row['args']])


@mark.integration
@mark.parametrize('option', ['-o', '-e'])
def test_merged_streams_win_over_configured_destination(temp_site: Path, option: str) -> None:
    """`-o` or `-e` given without `--capture` is the merged output stream, even with `task.output` set: nothing is
    captured or stored, and the rows record no paths."""
    out = Path(temp_site) / 'out'
    env = write_config(temp_site, f'[task]\noutput = "file://{out}/"\n')
    merged = Path(temp_site) / 'merged.txt'
    taskfile = create_taskfile(temp_site, ['echo out-0', 'echo err-0 >&2'])
    proc = run(['hs', 'cluster', str(taskfile), option, str(merged)], stdout=PIPE, stderr=PIPE, env=env, timeout=120)
    assert proc.returncode == exit_status.success, proc.stderr.decode()
    assert merged.read_text() == ('out-0\n' if option == '-o' else 'err-0\n')
    assert all(row['outpath'] is None and row['errpath'] is None for row in list_rows())
    assert not out.exists()
    assert not list((site_lib(temp_site) / 'task').rglob('*'))


@mark.integration
def test_client_configured_destination_turns_capture_on(temp_site: Path) -> None:
    """`hs client` with only `task.output` in its configuration captures each task to it, with no `--capture`."""
    from tests.conftest import free_port
    out = Path(temp_site) / 'out'
    env = {**write_config(temp_site, f'[task]\noutput = "file://{out}/"\n'), 'HYPERSHELL_SERVER_AUTH': 'k' * 32}
    port = str(free_port())
    taskfile = create_taskfile(temp_site, list(TASKS))
    server = Popen(['hs', 'server', str(taskfile), '-H', 'localhost', '-p', port, '--no-tls'],
                   stdout=DEVNULL, stderr=PIPE, stdin=DEVNULL, env=env)
    try:
        client = run(['hs', 'client', '-H', 'localhost', '-p', port, '--no-tls', '-N2', '-d', '1'],
                     stdout=PIPE, stderr=PIPE, stdin=DEVNULL, env=env, timeout=120)
        assert client.returncode == exit_status.success, client.stderr.decode()
        assert client.stdout == b''
        assert server.wait(timeout=60) == exit_status.success, server.stderr.read().decode()
    finally:
        if server.poll() is None:
            server.kill()
            server.wait()
    rows = list_rows()
    assert len(rows) == len(TASKS)
    for row in rows:
        assert row['outpath'] == str(out.joinpath(*output_io.shard(row['id']), f'{row["id"]}.out'))
        assert Path(row['outpath']).read_bytes() == out_bytes(TASKS[row['args']])
