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
    assert not [path for path in (site_lib(temp_site) / 'task').rglob('*')]  # Nothing spooled
    rc, _, stderr = main(['hs', 'info', row['id'], '--stdout'])
    assert rc == exit_status.runtime_error and 'unavailable' in stderr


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
