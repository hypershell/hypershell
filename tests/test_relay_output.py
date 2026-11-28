# SPDX-FileCopyrightText: 2026 Geoffrey Lentner
# SPDX-License-Identifier: Apache-2.0

"""Captured output at a relay's site, read upstream.

An upstream server and a relay run as separate processes over loopback, as in the relay end-to-end
tests. Given `task.output` (here an `s3://` location on a moto server), the relay's site clients
capture each task's output and store it there; the results carry the locators upstream, and the
upstream `hs info` reads the objects back byte for byte, with no file of the site's left to read.
"""


# Type annotations
from __future__ import annotations
from typing import Any, Dict, List

# Standard libs
import os
import time
import secrets
import sqlite3
from pathlib import Path
from subprocess import run, PIPE, DEVNULL

# External libs
from pytest import mark
from cmdkit.app import exit_status

# Internal libs
from tests import create_taskfile
from tests.test_dispatch_workload import Group, group, wait_listening  # noqa: fixture
from tests.test_relay_workload import start_relay
from tests.test_io_s3 import aws_env, moto_server, BUCKET  # noqa: fixtures
from hypershell.core.io import s3


DEADLINE = 180

# Each task writes bytes that are not UTF-8 (and a NUL) to both streams.
TASKS: Dict[str, int] = {f"printf '\\377\\000out-{n}\\n'; printf '\\376err-{n}\\n' >&2": n for n in range(4)}


def upstream_rows() -> List[Dict[str, Any]]:
    """Every task row of the upstream database."""
    with sqlite3.connect(os.environ['HYPERSHELL_DATABASE_FILE']) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute('SELECT * FROM task')]


def raw(argv: List[str]) -> tuple:
    """Run `argv` with warnings only logged; its exit status and output streams as bytes."""
    proc = run(argv, stdout=PIPE, stderr=PIPE, stdin=DEVNULL, timeout=120,
               env={**os.environ, 'HYPERSHELL_LOGGING_LEVEL': 'WARNING'})
    return proc.returncode, proc.stdout, proc.stderr


def run_through_relay(group: Group, **relay_env: str) -> List[Dict[str, Any]]:
    """Submit `TASKS`, serve them upstream, run them through one relay with `relay_env`; the upstream rows."""
    port, key = int(os.environ['HYPERSHELL_SERVER_PORT']), secrets.token_hex(16)
    deadline = time.monotonic() + DEADLINE
    taskfile = create_taskfile(group.site, list(TASKS))
    submit = group.start('submit', 'submit', str(taskfile))
    assert group.wait(submit, deadline) == 0, group.text('submit')
    server = group.start('server', 'server', '--restart', '-b', '4', '-H', 'localhost', '-p', str(port),
                         env={'HYPERSHELL_SERVER_AUTH': key})
    wait_listening(server, port, group, 'server')
    relay = start_relay(group, 'relay', port, key, 2, **relay_env)
    assert group.wait(server, deadline) == 0, group.text('server')
    assert group.wait(relay, deadline) == 0, group.text('relay')
    rows = upstream_rows()
    assert len(rows) == len(TASKS) and all(row['exit_status'] == 0 for row in rows), group.text('relay')
    return rows


@mark.integration
def test_relay_site_output_read_upstream(group: Group, moto_server: object) -> None:
    """With `task.output` an `s3://` location at the relay, site clients store each task's output there,
    the upstream row records the object, and the upstream `hs info` reads it with no site file left."""
    rows = run_through_relay(group, HYPERSHELL_TASK_OUTPUT=f's3://{BUCKET}/site/{{group}}/')
    for row in rows:
        for column, ext in (('outpath', 'out'), ('errpath', 'err')):
            assert row[column] == f's3://{BUCKET}/site/0/{row["id"]}.{ext}'
            assert s3.is_s3_uri(row[column])
        assert row['csvpath'] is None
    ids = {row['id'] for row in rows}
    spooled = [path for path in group.site.rglob('*') if path.suffix in ('.out', '.err') and path.stem in ids]
    assert len(spooled) == 2 * len(TASKS)  # The site clients' spool (kept by default)
    for path in spooled:
        path.unlink()  # Read from the store alone
    for row in rows:
        n = TASKS[row['args']]
        assert raw(['hs', 'info', row['id'], '--stdout']) == (exit_status.success, b'\xff\x00out-%d\n' % n, b'')
        assert raw(['hs', 'info', row['id'], '--stderr']) == (exit_status.success, b'', b'\xfeerr-%d\n' % n)


@mark.integration
def test_relay_without_destination_captures_nothing(group: Group) -> None:
    """Without `task.output` a relay's site clients do not capture: the upstream rows hold no output paths."""
    rows = run_through_relay(group)
    assert all(row['outpath'] is None and row['errpath'] is None for row in rows)
