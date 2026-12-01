# SPDX-FileCopyrightText: 2026 Geoffrey Lentner
# SPDX-License-Identifier: Apache-2.0

"""
SIGUSR1 or SIGUSR2 drains an autoscaling cluster, or a server autoscaling with relay sites, and ends the process with exit 0.

The autoscaler reads the signal in every state that can lead to a launch and ends there, so nothing
is launched after it. The cluster joins its autoscaler and its server together, so the server's
own drain (scheduling ends, connected clients finish what they hold and are told to shut down) is
what ends the process, and once it has ended the clients the cluster launched are waited on for a
bounded time, never terminated. The server autoscaling with relay sites publishes no new targets
after the signal, and is joined with its publisher the same way; a relay with no site client never
asks for work, so it never hears the shutdown, and is named retired on the topology instead.
"""


# Type annotations
from __future__ import annotations
from typing import Any, Dict, List, Optional, Tuple, Final

# Standard libs
import os
import re
import json
import sys
import time
import signal
import socket
import sqlite3
import subprocess
from pathlib import Path
from queue import Queue
from types import SimpleNamespace

# External libs
import pytest
from pytest import mark, MonkeyPatch
from cmdkit.app import exit_status
from sqlalchemy.exc import OperationalError

# Internal libs
import hypershell.core.signal
from tests.conftest import free_port
from tests.test_zone_autoscale import FakeProc, FakeLaunch
from hypershell.core.dispatch import Dispatcher
from hypershell.server import HeartMonitor, HeartbeatState
from hypershell.core.topology import Bounds, Entry, SiteRegistry, Topology, request_text
from hypershell.cluster import remote, watch, topology as topology_module
from hypershell.cluster.remote import AutoScaler, AutoScalerPhase, AutoScalerState, AutoScalingCluster
from hypershell.cluster.topology import (AutoScalingServer, TopologyPublisher, TopologyPublisherState,
                                         TopologyPublisherThread, idle_identities)
from hypershell.cluster.demand import ZoneRef


ADDRESS: Final[str] = '127.0.0.1'
"""Bind address of every cluster here, so nothing depends on resolving this host's name."""

HS: Final[str] = os.path.join(os.path.dirname(sys.executable), 'hs')
"""This tree's `hs`."""

DRAIN_ALLOWANCE: Final[float] = 10
"""Seconds within which a signalled process must exit once nothing it waits on is still running."""

START_TIMEOUT: Final[float] = 60
"""Seconds a child is given to reach the point where the test signals it."""

EXIT_TIMEOUT: Final[float] = 60
"""Seconds a signalled child is given to exit before the test fails (far beyond every bound asserted)."""

DRAIN_SIGNALS: Final[List[Any]] = [pytest.param(signal.SIGUSR1, id='SIGUSR1'),
                                   pytest.param(signal.SIGUSR2, id='SIGUSR2')]


@pytest.fixture
def no_signal(monkeypatch: MonkeyPatch) -> None:
    """No signal received, whatever an earlier test left."""
    monkeypatch.setattr(hypershell.core.signal, 'RECEIVED', None)


def received(monkeypatch: MonkeyPatch, signum: int) -> None:
    """The process has received `signum` (restored after the test)."""
    monkeypatch.setattr(hypershell.core.signal, 'RECEIVED', signum)


# --- The autoscaler stops on the signal ----------------------------------------------------------------


def scaler(started: List[FakeProc], init_size: int = 1) -> AutoScaler:
    """A fixed fleet of up to two in the default zone, launching fake clients into `started`."""
    return AutoScaler(FakeLaunch('default', started), policy='fixed', period=3600,
                      init_size=init_size, min_size=0, max_size=2)


@mark.unit
class TestAutoScalerSignal:
    """Each state that can lead to a launch reads the signal first, and ends the machine on it."""

    @mark.parametrize('signum', DRAIN_SIGNALS)
    def test_init_launches_nothing(self, monkeypatch: MonkeyPatch, signum: int) -> None:
        started: List[FakeProc] = []
        machine = scaler(started)
        received(monkeypatch, signum)
        assert machine.init() is AutoScalerState.FINAL
        assert started == [] and machine.signalled and not machine.exhausted

    @mark.parametrize('signum', DRAIN_SIGNALS)
    def test_wait_ends(self, monkeypatch: MonkeyPatch, signum: int) -> None:
        started: List[FakeProc] = []
        machine = scaler(started, init_size=0)
        machine.phase = AutoScalerPhase.STEADY
        received(monkeypatch, signum)
        assert machine.wait() is AutoScalerState.FINAL
        assert started == [] and machine.signalled and not machine.exhausted

    @mark.parametrize('signum', DRAIN_SIGNALS)
    def test_check_ends_before_reading(self, monkeypatch: MonkeyPatch, signum: int) -> None:
        started: List[FakeProc] = []
        machine = scaler(started, init_size=0)
        machine.phase = AutoScalerPhase.STEADY
        received(monkeypatch, signum)
        monkeypatch.setattr(machine, 'count_failures', lambda exited: pytest.fail('checked after the signal'))
        assert machine.check() is AutoScalerState.FINAL
        assert started == [] and machine.signalled and not machine.exhausted

    @mark.parametrize('signum', DRAIN_SIGNALS)
    def test_scale_launches_nothing_pending(self, monkeypatch: MonkeyPatch, signum: int) -> None:
        started: List[FakeProc] = []
        machine = scaler(started, init_size=0)
        machine.phase = AutoScalerPhase.STEADY
        machine.pending = {ZoneRef.from_name(None): 2}
        received(monkeypatch, signum)
        assert machine.scale() is AutoScalerState.FINAL
        assert started == [] and machine.signalled and not machine.exhausted

    def test_without_the_signal_init_launches(self, no_signal) -> None:
        started: List[FakeProc] = []
        machine = scaler(started)
        assert machine.init() is AutoScalerState.SCALE
        assert machine.scale() is AutoScalerState.INIT
        assert len(started) == 1 and not machine.signalled

    def test_the_signal_is_logged_once_and_kept(self, monkeypatch: MonkeyPatch, caplog) -> None:
        machine = scaler([], init_size=0)
        received(monkeypatch, signal.SIGUSR1)
        with caplog.at_level('INFO', logger='hypershell.cluster'):
            for _ in range(3):
                assert machine.wait() is AutoScalerState.FINAL
        stops = [r.getMessage() for r in caplog.records if r.getMessage().startswith('Autoscale stop')]
        assert stops == ['Autoscale stop (SIGUSR1: launching no more clients)']
        assert hypershell.core.signal.check_signal() == signal.SIGUSR1

    def test_the_machine_ends_at_its_next_state(self, monkeypatch: MonkeyPatch) -> None:
        """Run from START with the signal already received: the machine halts and launches nothing."""
        started: List[FakeProc] = []
        machine = scaler(started)
        received(monkeypatch, signal.SIGUSR1)
        machine.run()
        assert machine.state is AutoScalerState.HALT
        assert started == [] and machine.signalled


# --- Launched clients are waited on, never terminated ------------------------------------------------


class Untouchable(FakeProc):
    """A launched client that may be polled but never signalled; it exits once `exit_at` has passed."""

    def __init__(self, pid: int, exit_at: Optional[float], status: int = 0) -> None:
        super().__init__('default', pid)
        self.exit_at, self.exit_status = exit_at, status

    def poll(self) -> Optional[int]:
        if self.status is None and self.exit_at is not None and time.monotonic() >= self.exit_at:
            self.status = self.exit_status
        return self.status

    def terminate(self) -> None:
        pytest.fail('a launched client was terminated')

    kill = send_signal = terminate


@mark.unit
def test_wait_exits_returns_only_those_still_running() -> None:
    """Every process is polled until it exits or the wait ends; those still running are returned untouched."""
    now = time.monotonic()
    done, late, never = Untouchable(1, now), Untouchable(2, now + 0.3), Untouchable(3, None)
    started = time.monotonic()
    assert watch.wait_exits([done, late, never], timeout=1.0, interval=0.05) == [never]
    assert 0.9 <= time.monotonic() - started < 2
    assert (done.status, late.status, never.status) == (0, 0, None)
    started = time.monotonic()
    assert watch.wait_exits([done, late], timeout=5.0) == []
    assert time.monotonic() - started < 0.5


@mark.unit
def test_cluster_records_each_exit_and_warns_for_a_client_left_running(monkeypatch: MonkeyPatch, caplog) -> None:
    """After a drain, each exit is recorded as the autoscaler does, and a client still running is named and left."""
    cluster = AutoScalingCluster(launcher='false', bind=(ADDRESS, free_port()))
    actuator = cluster.autoscaler.machine.actuator
    now = time.monotonic()
    clean, failed, left = Untouchable(101, now), Untouchable(102, now + 0.1, status=3), Untouchable(103, None)
    actuator.clients = [clean, failed, left]
    monkeypatch.setattr(remote, 'LAUNCHED_EXIT_WAIT', 0.5)
    with caplog.at_level('INFO', logger='hypershell.cluster'):
        cluster.wait_launched()
    messages = [r.getMessage() for r in caplog.records]
    assert 'Autoscale client disconnected (101)' in messages
    assert 'Autoscale client (102, zone: default) exited with status 3' in messages
    assert 'Autoscale client (103, zone: default) still running after 0.5 seconds - left running' in messages
    assert actuator.clients == [left] and left.status is None


@mark.unit
def test_the_actuator_counts_each_failed_exit_once() -> None:
    """Each launched process cleaned after a non-zero exit is counted once, never one that exited 0 or still runs."""
    cluster = AutoScalingCluster(launcher='false', bind=(ADDRESS, free_port()))
    actuator = cluster.autoscaler.machine.actuator
    procs = [FakeProc('default', pid) for pid in (1, 2, 3, 4)]
    procs[0].status, procs[1].status, procs[2].status = 0, 7, 1
    actuator.clients = list(procs)
    assert actuator.failed == 0
    actuator.clean()
    assert actuator.failed == 2 and actuator.clients == [procs[3]]
    actuator.clean()
    assert actuator.failed == 2
    procs[3].status = 9
    actuator.clean()
    assert actuator.failed == 3 and actuator.clients == []


# --- The server is held up for a client still starting -----------------------------------------------


def monitor(hold=None) -> HeartMonitor:
    """A heart monitor with no client left and scheduling over, with `hold` if given."""
    queues = SimpleNamespace(scheduled=Queue(1), completed=Queue(1), heartbeat=Queue(), confirmed=Queue(),
                             dispatcher=Dispatcher())
    machine = HeartMonitor(queue=queues, evict_after=10, in_memory=True)
    machine.startup_phase = False
    machine.scheduler_done = True
    if hold is not None:
        machine.hold = hold
    return machine


@mark.unit
class TestHeartMonitorHold:
    """With no hold the heart monitor ends exactly as before; a hold keeps it from ending only while true."""

    def test_without_a_hold_it_ends_once_no_client_is_left(self) -> None:
        machine = monitor()
        assert machine.hold is None
        assert machine.switch_mode() is HeartbeatState.FINAL

    def test_without_a_hold_the_other_modes_are_unchanged(self) -> None:
        machine = monitor()
        machine.startup_phase = True
        assert machine.switch_mode() is HeartbeatState.NEXT
        machine.startup_phase, machine.should_signal = False, True
        assert machine.switch_mode() is HeartbeatState.SIGNAL
        machine.should_signal, machine.scheduler_done = False, False
        assert machine.switch_mode() in (HeartbeatState.NEXT, HeartbeatState.CHECK)

    def test_a_hold_keeps_it_from_ending_only_while_true(self) -> None:
        holding = [True]
        machine = monitor(hold=lambda: holding[0])
        assert machine.switch_mode() in (HeartbeatState.NEXT, HeartbeatState.CHECK)
        holding[0] = False
        assert machine.switch_mode() is HeartbeatState.FINAL

    def test_a_hold_is_read_only_when_it_would_end(self) -> None:
        def hold() -> bool:
            pytest.fail('the hold was read while the heart monitor would not end')
        machine = monitor(hold=hold)
        machine.scheduler_done = False
        assert machine.switch_mode() in (HeartbeatState.NEXT, HeartbeatState.CHECK)
        machine.scheduler_done, machine.should_signal = True, True
        assert machine.switch_mode() is HeartbeatState.SIGNAL


def holding_cluster(monkeypatch: MonkeyPatch, *procs: FakeProc, registered: int = 0) -> AutoScalingCluster:
    """An autoscaling cluster that launched `procs`, with `registered` clients seen by its server."""
    cluster = AutoScalingCluster(launcher='false', bind=(ADDRESS, free_port()))
    actuator = cluster.autoscaler.machine.actuator
    actuator.clients, actuator.started = list(procs), len(procs)
    monkeypatch.setattr(remote, 'client_registrations', lambda: (registered, 0))
    return cluster


@mark.unit
class TestClusterHoldsServer:
    """The cluster holds its server after the signal while a client it launched may not have registered."""

    def test_the_cluster_sets_the_hold_on_its_server(self, no_signal, monkeypatch: MonkeyPatch) -> None:
        cluster = holding_cluster(monkeypatch, FakeProc('default', 1))
        assert cluster.server.heartmonitor.machine.hold == cluster.holds_server

    def test_never_before_the_signal(self, no_signal, monkeypatch: MonkeyPatch) -> None:
        assert not holding_cluster(monkeypatch, FakeProc('default', 1)).holds_server()

    @mark.parametrize('signum', DRAIN_SIGNALS)
    def test_while_a_launched_client_is_running_and_not_registered(self, monkeypatch: MonkeyPatch,
                                                                  signum: int) -> None:
        received(monkeypatch, signum)
        first, late = FakeProc('default', 1), FakeProc('default', 2)
        first.status = 0
        cluster = holding_cluster(monkeypatch, first, late, registered=1)
        assert cluster.holds_server()
        monkeypatch.setattr(remote, 'client_registrations', lambda: (2, 0))
        assert not cluster.holds_server()

    def test_released_once_no_launched_client_is_running(self, monkeypatch: MonkeyPatch) -> None:
        received(monkeypatch, signal.SIGUSR1)
        late = FakeProc('default', 2)
        cluster = holding_cluster(monkeypatch, late, registered=0)
        assert cluster.holds_server()
        late.status = 7  # It exited without registering.
        assert not cluster.holds_server()

    @mark.parametrize('cleaned', [pytest.param(False, id='listed'), pytest.param(True, id='cleaned')])
    def test_a_failed_launch_stops_counting(self, monkeypatch: MonkeyPatch, cleaned: bool) -> None:
        received(monkeypatch, signal.SIGUSR1)
        failed, lingering = FakeProc('default', 1), FakeProc('default', 2)
        failed.status = 7  # It exited before the signal without registering.
        cluster = holding_cluster(monkeypatch, failed, lingering, registered=1)
        if cleaned:
            cluster.autoscaler.machine.actuator.clean()
            assert cluster.autoscaler.machine.actuator.failed == 1
        # The second launch registered; its process still runs after its client has left.
        assert not cluster.holds_server()

    def test_a_failed_launch_still_holds_for_a_client_still_starting(self, monkeypatch: MonkeyPatch) -> None:
        received(monkeypatch, signal.SIGUSR1)
        failed, late = FakeProc('default', 1), FakeProc('default', 2)
        failed.status = 7
        cluster = holding_cluster(monkeypatch, failed, late, registered=0)
        assert cluster.holds_server()
        monkeypatch.setattr(remote, 'client_registrations', lambda: (1, 0))
        assert not cluster.holds_server()

    def test_a_launch_that_exited_0_still_counts(self, monkeypatch: MonkeyPatch) -> None:
        received(monkeypatch, signal.SIGUSR1)
        drained, late = FakeProc('default', 1), FakeProc('default', 2)
        drained.status = 0
        cluster = holding_cluster(monkeypatch, drained, late, registered=1)
        cluster.autoscaler.machine.actuator.clean()
        assert cluster.autoscaler.machine.actuator.failed == 0
        assert cluster.holds_server()

    def test_a_locked_database_holds_until_the_next_read(self, monkeypatch: MonkeyPatch) -> None:
        received(monkeypatch, signal.SIGUSR1)
        cluster = holding_cluster(monkeypatch, FakeProc('default', 1))
        locked = OperationalError('SELECT', {}, sqlite3.OperationalError('database is locked'))
        monkeypatch.setattr(remote, 'client_registrations', lambda: (_ for _ in ()).throw(locked))
        assert cluster.holds_server()
        failed = OperationalError('SELECT', {}, sqlite3.OperationalError('no such table: client'))
        monkeypatch.setattr(remote, 'client_registrations', lambda: (_ for _ in ()).throw(failed))
        with pytest.raises(OperationalError):
            cluster.holds_server()


# --- The process ends ---------------------------------------------------------------------------------


def kill_group(proc: subprocess.Popen) -> None:
    """Kill every process left in the session `proc` leads, then reap `proc`."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass  # Group already gone
    proc.wait()


def hs_env() -> Dict[str, str]:
    """The test's environment, with this tree's `hs` first on PATH, so launched clients run it too."""
    return {**os.environ, 'PATH': os.pathsep.join([os.path.dirname(HS), os.environ.get('PATH', '')])}


def hs(site: Path, *args: str) -> str:
    """Run `hs` with `args` in `site`; return its standard output."""
    done = subprocess.run([HS, *args], cwd=site, env=hs_env(), capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout


def until(predicate, timeout: float = START_TIMEOUT, interval: float = 0.25) -> bool:
    """Poll `predicate` until it holds or `timeout` expires."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


def client_rows(site: Path) -> List[Tuple[str, Optional[str], int]]:
    """Every client row in the site's database: id, `disconnected_at`, `evicted`."""
    with sqlite3.connect(site / 'local.db') as db:
        return db.execute('SELECT id, disconnected_at, evicted FROM client').fetchall()


def signal_and_wait(proc: subprocess.Popen, signum: int, log_path: Path) -> Tuple[int, float]:
    """Send `signum` to `proc` and wait for it to exit; return its status and the seconds it took."""
    sent = time.monotonic()
    proc.send_signal(signum)
    try:
        status = proc.wait(timeout=EXIT_TIMEOUT)
    except subprocess.TimeoutExpired:
        pytest.fail(f'Process did not exit within {EXIT_TIMEOUT}s of the signal:\n' + log_path.read_text()[-4000:])
    return status, time.monotonic() - sent


def start_cluster(site: Path, *args: str, env: Optional[Dict[str, str]] = None) -> Tuple[subprocess.Popen, Path]:
    """Start an autoscaling `hs cluster` in `site` on loopback, launching clients with `env`, in its own session.

    Variables in `env` are added to the test's environment, for the cluster and the clients it launches.
    """
    log_path = site / f'cluster-{time.monotonic_ns()}.log'
    argv = [HS, 'cluster', '--autoscaling', 'dynamic', '-P', '1', '-X', '0', '-Y', '1', '--launcher', 'env',
            '--no-tls', '-H', ADDRESS, '-p', str(free_port()), *args]
    with open(log_path, mode='w') as stream:
        proc = subprocess.Popen(argv, cwd=site, env={**hs_env(), **(env or {})}, stdin=subprocess.DEVNULL,
                                stdout=stream, stderr=stream, start_new_session=True)
    return proc, log_path


@mark.integration
@mark.parametrize('signum', DRAIN_SIGNALS)
def test_cluster_with_a_client_drains_and_exits(temp_site: Path, signum: int) -> None:
    """One client runs one short task; on the signal it disconnects, its process exits 0, and so does the cluster."""
    site = Path(temp_site)
    proc, log_path = start_cluster(site, '-I', '1')
    try:
        hs(site, 'submit', 'sleep', '1')
        assert until(lambda: hs(site, 'list', '-C', '--count').strip() == '1'), log_path.read_text()[-4000:]
        assert until(lambda: len(client_rows(site)) == 1), log_path.read_text()[-4000:]
        status, elapsed = signal_and_wait(proc, signum, log_path)
    finally:
        kill_group(proc)
    log_text = log_path.read_text()
    assert status == exit_status.success, log_text[-4000:]
    assert elapsed <= DRAIN_ALLOWANCE, f'{elapsed:.1f}s\n' + log_text[-4000:]
    name = signal.Signals(signum).name
    assert f'Autoscale stop ({name}: launching no more clients)' in log_text
    launched = re.findall(r'Autoscale adding client \((\d+), zone: default\)', log_text)
    assert len(launched) == 1, log_text[-4000:]
    assert f'Autoscale client disconnected ({launched[0]})' in log_text
    assert 'exited with status' not in log_text and 'still running after' not in log_text
    [(_, disconnected_at, evicted)] = client_rows(site)
    assert disconnected_at is not None and not evicted
    assert hs(site, 'list', '-S', '--count').strip() == '1'


# --- No client connected ------------------------------------------------------------------------------


DELAY_START: Final[float] = 5
"""Seconds a launched client waits before it connects, in the test that signals the cluster meanwhile."""


@mark.integration
def test_cluster_with_no_client_ever_connected_exits(temp_site: Path) -> None:
    """With nothing to run and no client launched, the signal stops the server outright and the cluster exits 0."""
    site = Path(temp_site)
    proc, log_path = start_cluster(site, '-I', '0')
    try:
        assert until(lambda: 'Autoscale start' in log_path.read_text()), log_path.read_text()[-4000:]
        time.sleep(2)  # At least one autoscale period passes with nothing launched.
        status, elapsed = signal_and_wait(proc, signal.SIGUSR1, log_path)
    finally:
        kill_group(proc)
    log_text = log_path.read_text()
    assert status == exit_status.success, log_text[-4000:]
    assert elapsed <= DRAIN_ALLOWANCE, f'{elapsed:.1f}s\n' + log_text[-4000:]
    assert 'No client ever connected - stopping server' in log_text
    assert 'Autoscale adding client' not in log_text
    assert client_rows(site) == []


@mark.integration
def test_cluster_waits_for_a_client_still_starting(temp_site: Path) -> None:
    """A client launched before the signal and still in its start-up delay registers, drains and exits 0; so does the cluster."""
    site = Path(temp_site)
    proc, log_path = start_cluster(site, '-I', '1', '--delay-start', str(DELAY_START))
    try:
        assert until(lambda: 'Autoscale adding client' in log_path.read_text()), log_path.read_text()[-4000:]
        assert client_rows(site) == []
        status, elapsed = signal_and_wait(proc, signal.SIGUSR1, log_path)
    finally:
        kill_group(proc)
    log_text = log_path.read_text()
    assert status == exit_status.success, log_text[-4000:]
    assert elapsed <= DELAY_START + DRAIN_ALLOWANCE, f'{elapsed:.1f}s\n' + log_text[-4000:]
    assert 'No client ever connected' not in log_text
    [pid] = re.findall(r'Autoscale adding client \((\d+), zone: default\)', log_text)
    assert f'Autoscale client disconnected ({pid})' in log_text
    [(_, disconnected_at, evicted)] = client_rows(site)
    assert disconnected_at is not None and not evicted


@mark.integration
def test_cluster_whose_client_left_before_the_signal_exits(temp_site: Path) -> None:
    """A client that connected and idled out before the signal: the server ends by itself and the cluster exits 0."""
    site = Path(temp_site)
    proc, log_path = start_cluster(site, '-I', '1', '-T', '2')
    try:
        assert until(lambda: 'Autoscale client disconnected' in log_path.read_text()), log_path.read_text()[-4000:]
        [(_, disconnected_at, _)] = client_rows(site)
        assert disconnected_at is not None
        status, elapsed = signal_and_wait(proc, signal.SIGUSR1, log_path)
    finally:
        kill_group(proc)
    log_text = log_path.read_text()
    assert status == exit_status.success, log_text[-4000:]
    assert elapsed <= DRAIN_ALLOWANCE, f'{elapsed:.1f}s\n' + log_text[-4000:]
    assert 'No client ever connected' not in log_text
    assert len(re.findall(r'Autoscale adding client', log_text)) == 1, log_text[-4000:]
    [(_, _, evicted)] = client_rows(site)
    assert not evicted


# --- A client still starting at the signal, after another has connected ------------------------------


LATE_WRAPPER: Final[str] = """\
#!/bin/sh
# Launch number LATE_FROM and later wait LATE_DELAY seconds first (or exit 7 without starting, with
# LATE_FAIL); every launch's number and exit status is recorded in LATE_DIR.
mkdir -p "$LATE_DIR"
n=$(ls "$LATE_DIR" | grep -c '^launch[.]')
n=$((n + 1))
touch "$LATE_DIR/launch.$n"
if [ "$n" -ge "$LATE_FROM" ]; then
  sleep "$LATE_DELAY"
  if [ -n "${LATE_FAIL:-}" ]; then
    echo "$n 7" > "$LATE_DIR/exit.$n"
    exit 7
  fi
fi
"$@"
rc=$?
echo "$n $rc" > "$LATE_DIR/exit.$n"
exit $rc
"""
"""Launcher wrapper that delays (or fails) every launch from the LATE_FROM-th on, and records each exit."""

LATE_DELAY: Final[float] = 10
"""Seconds the late launch waits before its client starts (the reviewer's repro)."""


def start_late_cluster(site: Path, delay: float, *args: str, fail: bool = False) -> Tuple[subprocess.Popen, Path]:
    """Start an autoscaling `hs cluster` in `site` whose second and later launches wait `delay` seconds first."""
    wrapper = site / 'late.sh'
    wrapper.write_text(LATE_WRAPPER)
    log_path = site / f'cluster-{time.monotonic_ns()}.log'
    env = {**hs_env(), 'LATE_DIR': str(site / 'launches'), 'LATE_FROM': '2', 'LATE_DELAY': f'{delay:g}',
           'LATE_FAIL': '1' if fail else ''}
    argv = [HS, 'cluster', '--autoscaling', 'dynamic', '-P', '1', '--launcher', f'sh {wrapper}',
            '--no-tls', '-H', ADDRESS, '-p', str(free_port()), *args]
    with open(log_path, mode='w') as stream:
        proc = subprocess.Popen(argv, cwd=site, env=env, stdin=subprocess.DEVNULL, stdout=stream, stderr=stream,
                                start_new_session=True)
    return proc, log_path


def launch_exits(site: Path) -> Dict[int, int]:
    """The exit status the wrapper recorded for each launch, by launch number."""
    exits = {}
    for path in (site / 'launches').glob('exit.*'):
        number, status = path.read_text().split()
        exits[int(number)] = int(status)
    return exits


def launches(log_text: str) -> List[str]:
    """The pid of every client the cluster launched, in launch order."""
    return re.findall(r'Autoscale adding client \((\d+), zone: default\)', log_text)


@mark.integration
def test_cluster_holds_its_server_for_a_client_still_starting(temp_site: Path) -> None:
    """The first client idled out; the second is still starting at the signal: it registers, drains, and exits 0."""
    site = Path(temp_site)
    proc, log_path = start_late_cluster(site, LATE_DELAY, '-I', '1', '-X', '1', '-Y', '1', '-T', '2')
    try:
        assert until(lambda: len(launches(log_path.read_text())) == 2), log_path.read_text()[-4000:]
        assert until(lambda: launch_exits(site).get(1) is not None), log_path.read_text()[-4000:]
        assert 2 not in launch_exits(site)
        status, elapsed = signal_and_wait(proc, signal.SIGUSR1, log_path)
    finally:
        kill_group(proc)
    log_text = log_path.read_text()
    assert status == exit_status.success, log_text[-4000:]
    assert elapsed <= LATE_DELAY + DRAIN_ALLOWANCE, f'{elapsed:.1f}s\n' + log_text[-4000:]
    assert len(launches(log_text)) == 2, log_text[-4000:]
    assert launch_exits(site) == {1: 0, 2: 0}, log_text[-4000:]
    assert 'still running after' not in log_text and 'exited with status' not in log_text
    rows = client_rows(site)
    assert len(rows) == 2 and all(disconnected_at is not None and not evicted
                                  for _, disconnected_at, evicted in rows), rows


@mark.integration
def test_cluster_holds_its_server_for_a_client_starting_beside_a_busy_one(temp_site: Path) -> None:
    """One client runs a task at the signal and a second is still starting: both drain and exit 0, as does the cluster."""
    site = Path(temp_site)
    proc, log_path = start_late_cluster(site, LATE_DELAY, '-I', '1', '-X', '2', '-Y', '2')
    try:
        hs(site, 'submit', 'sleep', '4')
        assert until(lambda: len(launches(log_path.read_text())) == 2), log_path.read_text()[-4000:]
        assert until(lambda: len(client_rows(site)) == 1), log_path.read_text()[-4000:]
        assert until(lambda: hs(site, 'list', '-w', 'start_time != null', '--count').strip() == '1')
        status, elapsed = signal_and_wait(proc, signal.SIGUSR1, log_path)
    finally:
        kill_group(proc)
    log_text = log_path.read_text()
    assert status == exit_status.success, log_text[-4000:]
    assert elapsed <= LATE_DELAY + DRAIN_ALLOWANCE, f'{elapsed:.1f}s\n' + log_text[-4000:]
    assert launch_exits(site) == {1: 0, 2: 0}, log_text[-4000:]
    rows = client_rows(site)
    assert len(rows) == 2 and all(disconnected_at is not None and not evicted
                                  for _, disconnected_at, evicted in rows), rows
    assert hs(site, 'list', '-S', '--count').strip() == '1'


@mark.integration
def test_cluster_releases_its_server_when_the_late_client_never_starts(temp_site: Path) -> None:
    """A client still starting at the signal exits without registering: the hold ends and the cluster exits 0."""
    site = Path(temp_site)
    delay = 4
    proc, log_path = start_late_cluster(site, delay, '-I', '1', '-X', '1', '-Y', '1', '-T', '2', fail=True)
    try:
        assert until(lambda: len(launches(log_path.read_text())) == 2), log_path.read_text()[-4000:]
        assert until(lambda: launch_exits(site).get(1) is not None), log_path.read_text()[-4000:]
        status, elapsed = signal_and_wait(proc, signal.SIGUSR1, log_path)
    finally:
        kill_group(proc)
    log_text = log_path.read_text()
    assert status == exit_status.success, log_text[-4000:]
    assert elapsed <= delay + DRAIN_ALLOWANCE, f'{elapsed:.1f}s\n' + log_text[-4000:]
    assert launch_exits(site) == {1: 0, 2: 7}, log_text[-4000:]
    late = launches(log_text)[1]
    assert f'Autoscale client ({late}, zone: default) exited with status 7' in log_text
    [(_, disconnected_at, evicted)] = client_rows(site)
    assert disconnected_at is not None and not evicted


LINGER_WRAPPER: Final[str] = """\
#!/bin/sh
# Launch 1 exits 7 without starting its client; every later launch runs its client, records its exit
# status in LATE_DIR, then lingers LINGER seconds before it exits with that status.
mkdir -p "$LATE_DIR"
n=$(ls "$LATE_DIR" | grep -c '^launch[.]')
n=$((n + 1))
touch "$LATE_DIR/launch.$n"
if [ "$n" -eq 1 ]; then
  echo "$n 7" > "$LATE_DIR/exit.$n"
  exit 7
fi
"$@"
rc=$?
echo "$n $rc" > "$LATE_DIR/exit.$n"
sleep "$LINGER"
exit $rc
"""
"""Launcher wrapper whose first launch fails and whose later launches outlive their clients."""

LINGER: Final[float] = 30
"""Seconds a launch of the linger wrapper runs on after its client has exited."""


@mark.integration
def test_cluster_after_a_failed_launch_leaves_a_lingering_launch_running(temp_site: Path) -> None:
    """Launch 1 failed; launch 2 registered and outlives its client: the hold ends, and the cluster exits 0 after its bounded wait."""
    site = Path(temp_site)
    wrapper = site / 'linger.sh'
    wrapper.write_text(LINGER_WRAPPER)
    log_path = site / f'cluster-{time.monotonic_ns()}.log'
    env = {**hs_env(), 'LATE_DIR': str(site / 'launches'), 'LINGER': f'{LINGER:g}'}
    argv = [HS, 'cluster', '--autoscaling', 'fixed', '-P', '1', '-I', '1', '-X', '1', '-Y', '1',
            '--launcher', f'sh {wrapper}', '--no-tls', '-H', ADDRESS, '-p', str(free_port())]
    with open(log_path, mode='w') as stream:
        proc = subprocess.Popen(argv, cwd=site, env=env, stdin=subprocess.DEVNULL, stdout=stream, stderr=stream,
                                start_new_session=True)
    try:
        assert until(lambda: len(launches(log_path.read_text())) == 2), log_path.read_text()[-4000:]
        assert until(lambda: [row[1] for row in client_rows(site)] == [None]), log_path.read_text()[-4000:]
        assert launch_exits(site) == {1: 7}
        status, elapsed = signal_and_wait(proc, signal.SIGUSR1, log_path)
    finally:
        kill_group(proc)
    log_text = log_path.read_text()
    assert status == exit_status.success, log_text[-4000:]
    assert elapsed <= watch.LAUNCHED_EXIT_WAIT + DRAIN_ALLOWANCE < LINGER, f'{elapsed:.1f}s\n' + log_text[-4000:]
    assert launch_exits(site) == {1: 7, 2: 0}, log_text[-4000:]
    first, lingering = launches(log_text)
    assert f'Autoscale client ({first}, zone: default) exited with status 7' in log_text
    assert (f'Autoscale client ({lingering}, zone: default) still running after '
            f'{watch.LAUNCHED_EXIT_WAIT:g} seconds - left running') in log_text
    [(_, disconnected_at, evicted)] = client_rows(site)
    assert disconnected_at is not None and not evicted


# --- The autoscaling server ---------------------------------------------------------------------------


AUTH: Final[str] = 'autoscale-drain-key-0123456789'
"""Key of every autoscaling server here, passed in the environment."""


def publisher_on(registry: SiteRegistry, dispatcher: Dispatcher) -> TopologyPublisher:
    """A fixed-policy publisher over `registry` onto `dispatcher`, that must not read the database."""
    return TopologyPublisher(dispatcher, registry, policy='fixed', period=3600)


@mark.unit
class TestPublisherSignal:
    """The publisher's wait and check read the signal first; from then on it neither plans nor publishes."""

    @mark.parametrize('signum', DRAIN_SIGNALS)
    def test_check_neither_plans_nor_publishes(self, monkeypatch: MonkeyPatch, signum: int) -> None:
        dispatcher = Dispatcher()
        machine = publisher_on(SiteRegistry(), dispatcher)
        monkeypatch.setattr(topology_module, 'read_zone_loads', lambda *args, **kwargs: pytest.fail('planned'))
        received(monkeypatch, signum)
        assert machine.check() is TopologyPublisherState.DRAIN
        assert dispatcher.published is None and machine.checks == 0 and machine.signalled

    def test_wait_ends_its_wait_and_logs_once(self, monkeypatch: MonkeyPatch, caplog) -> None:
        machine = publisher_on(SiteRegistry(), Dispatcher())
        received(monkeypatch, signal.SIGUSR2)
        with caplog.at_level('INFO', logger='hypershell.cluster'):
            for _ in range(3):
                assert machine.wait() is TopologyPublisherState.DRAIN
        stops = [r.getMessage() for r in caplog.records if r.getMessage().startswith('Autoscale stop')]
        assert stops == ['Autoscale stop (SIGUSR2: publishing no new targets)']

    def test_without_the_signal_it_waits(self, no_signal) -> None:
        machine = publisher_on(SiteRegistry(), Dispatcher())
        assert machine.wait() is TopologyPublisherState.WAIT and not machine.signalled


def start_server(site: Path, *args: str, env: Optional[Dict[str, str]] = None) -> Tuple[subprocess.Popen, Path, int]:
    """Start `hs server --autoscaling` in `site` on loopback, in its own session; return it, its log and port."""
    port = free_port()
    log_path = site / f'server-{time.monotonic_ns()}.log'
    env = {**hs_env(), 'HYPERSHELL_SERVER_AUTH': AUTH, **(env or {})}
    argv = [HS, 'server', '--autoscaling', '--no-tls', '-H', ADDRESS, '-p', str(port), '-P', '2', *args]
    with open(log_path, mode='w') as stream:
        proc = subprocess.Popen(argv, cwd=site, env=env, stdin=subprocess.DEVNULL, stdout=stream, stderr=stream,
                                start_new_session=True)
    return proc, log_path, port


@mark.integration
@mark.parametrize('signum', DRAIN_SIGNALS)
def test_server_with_no_relay_ever_connected_exits(temp_site: Path, signum: int) -> None:
    """With no relay, the signal stops the server outright and the process exits 0."""
    site = Path(temp_site)
    proc, log_path, _ = start_server(site)
    try:
        assert until(lambda: 'Autoscale start' in log_path.read_text()), log_path.read_text()[-4000:]
        time.sleep(1)
        status, elapsed = signal_and_wait(proc, signum, log_path)
    finally:
        kill_group(proc)
    log_text = log_path.read_text()
    assert status == exit_status.success, log_text[-4000:]
    assert elapsed <= DRAIN_ALLOWANCE, f'{elapsed:.1f}s\n' + log_text[-4000:]
    assert f'Autoscale stop ({signal.Signals(signum).name}: publishing no new targets)' in log_text
    assert 'No relay ever connected - stopping server' in log_text



# --- Idle relays are retired while the server drains ----------------------------------------------------


BOUNDS: Final[Bounds] = Bounds(min=0, max=3, init=0)

RELAY_HEARTRATE: Final[float] = 10
"""Seconds between a relay's beats upstream (`relay.upstream.heartrate`, by default); it reads the topology after each.

An idle relay is named retired once a beat after the signal reports no site client, and reads that
after its next beat: two of these periods.
"""


def relay(registry: SiteRegistry, name: str, instance: Optional[str], site: str = 'A', **clients: int) -> None:
    """Record relay `name` at `site` with one identity per zone in `clients`, each advertising its launched count."""
    for zone, count in clients.items():
        registry.record(f'{name}-{zone}', site=site, zone=zone, bounds=BOUNDS, clients=count, host=f'h-{name}',
                        instance=instance)


def reply(dispatcher: Dispatcher, *identities: str) -> Dict[str, Any]:
    """The reply a relay with `identities` reads."""
    return json.loads(dispatcher.topology(request_text('A', list(identities))))


@mark.unit
def test_idle_identities_names_whole_relays_only() -> None:
    """A relay is idle only when every identity of it advertises no client; a record with no instance key stands alone."""
    registry = SiteRegistry()
    relay(registry, 'a', 'i1', cpu=0, highmem=0)
    relay(registry, 'b', 'i2', cpu=1, highmem=0)
    relay(registry, 'c', 'i3', site='B', cpu=0)
    relay(registry, 'd', None, cpu=0)
    relay(registry, 'e', None, gpu=2)
    assert idle_identities(registry.snapshot()) == frozenset({'a-cpu', 'a-highmem', 'c-cpu', 'd-cpu'})


@mark.unit
def test_idle_identities_counts_only_beats_after(monkeypatch: MonkeyPatch) -> None:
    """With `after`, a relay is idle only when every identity of it reports no client on a beat numbered above it."""
    registry = SiteRegistry()
    relay(registry, 'a', 'i1', cpu=0, highmem=0)
    relay(registry, 'b', 'i2', cpu=0)
    relay(registry, 'd', None, cpu=0)
    after = registry.beats
    assert idle_identities(registry.snapshot(), after=after) == frozenset()
    relay(registry, 'a', 'i1', cpu=0)  # Only one of its identities has beaten since.
    relay(registry, 'b', 'i2', cpu=1)  # It launched a client before `after`, reported on this beat.
    relay(registry, 'd', None, cpu=0)
    assert idle_identities(registry.snapshot(), after=after) == frozenset({'d-cpu'})
    relay(registry, 'a', 'i1', highmem=0)
    assert idle_identities(registry.snapshot(), after=after) == frozenset({'a-cpu', 'a-highmem', 'd-cpu'})


@mark.unit
def test_the_registry_numbers_every_beat() -> None:
    """Each advertisement recorded is numbered after every earlier one, whichever identity sent it."""
    registry = SiteRegistry()
    assert registry.beats == 0
    first = registry.record('a-cpu', site='A', zone='cpu', bounds=BOUNDS, clients=0, host='h')
    second = registry.record('b-cpu', site='A', zone='cpu', bounds=BOUNDS, clients=0, host='h')
    again = registry.record('a-cpu', site='A', zone='cpu', bounds=BOUNDS, clients=0, host='h')
    assert (first.beat, second.beat, again.beat, registry.beats) == (1, 2, 3, 3)
    assert again.registered == first.registered


def draining(registry: SiteRegistry, dispatcher: Dispatcher, monkeypatch: MonkeyPatch) -> TopologyPublisher:
    """A publisher over `registry` that has just seen SIGUSR1, its passes not waiting."""
    monkeypatch.setattr(topology_module, 'DRAIN_INTERVAL', 0)
    machine = publisher_on(registry, dispatcher)
    received(monkeypatch, signal.SIGUSR1)
    assert machine.wait() is TopologyPublisherState.DRAIN
    return machine


@mark.unit
class TestDrainWaitsForABeatAfterTheSignal:
    """A relay is named retired only once a beat received after the signal still reports no site client."""

    def test_a_relay_last_heard_before_the_signal_is_not_retired(self, monkeypatch: MonkeyPatch) -> None:
        registry, dispatcher = SiteRegistry(), Dispatcher()
        relay(registry, 'a', 'i1', cpu=0)  # Reported no client, then launched one, then the signal.
        dispatcher.publish(Topology('server:1', {'a-cpu': Entry('cpu', 1, 0)}, checks=3))
        machine = draining(registry, dispatcher, monkeypatch)
        for _ in range(3):
            assert machine.drain() is TopologyPublisherState.DRAIN
        assert dispatcher.published.retired == frozenset()
        assert 'retired' not in reply(dispatcher, 'a-cpu')

    def test_a_beat_after_the_signal_with_no_client_retires_it(self, monkeypatch: MonkeyPatch) -> None:
        registry, dispatcher = SiteRegistry(), Dispatcher()
        relay(registry, 'a', 'i1', cpu=0)
        dispatcher.publish(Topology('server:1', {'a-cpu': Entry('cpu', 0, 0)}, checks=3))
        machine = draining(registry, dispatcher, monkeypatch)
        machine.drain()
        relay(registry, 'a', 'i1', cpu=0)
        assert machine.drain() is TopologyPublisherState.DRAIN
        assert dispatcher.published.retired == frozenset({'a-cpu'})
        assert reply(dispatcher, 'a-cpu')['retired'] is True

    def test_a_beat_after_the_signal_with_a_client_drains_it(self, monkeypatch: MonkeyPatch) -> None:
        registry, dispatcher = SiteRegistry(), Dispatcher()
        relay(registry, 'a', 'i1', cpu=0)
        dispatcher.publish(Topology('server:1', {'a-cpu': Entry('cpu', 1, 0)}, checks=3))
        machine = draining(registry, dispatcher, monkeypatch)
        relay(registry, 'a', 'i1', cpu=1)  # The client it launched before the signal, still starting.
        for _ in range(3):
            machine.drain()
            relay(registry, 'a', 'i1', cpu=1)  # Still running: it connects and finishes its task.
        assert dispatcher.published.retired == frozenset()
        relay(registry, 'a', 'i1', cpu=0)  # Told to shut down, it has exited.
        machine.drain()
        assert dispatcher.published.retired == frozenset({'a-cpu'})

    def test_a_relay_that_registers_after_the_signal_is_retired_on_its_beat(self, monkeypatch: MonkeyPatch) -> None:
        registry, dispatcher = SiteRegistry(), Dispatcher()
        dispatcher.publish(Topology('server:1', {}, checks=3))
        machine = draining(registry, dispatcher, monkeypatch)
        relay(registry, 'a', 'i1', cpu=0)
        machine.drain()
        assert dispatcher.published.retired == frozenset({'a-cpu'})


@mark.unit
def test_drain_retires_idle_relays_under_the_same_version(monkeypatch: MonkeyPatch, caplog) -> None:
    """Each pass names the relays whose beat since the signal reports no client, never part of one; the plan is kept."""
    monkeypatch.setattr(topology_module, 'DRAIN_INTERVAL', 0)
    registry = SiteRegistry()
    relay(registry, 'a', 'i1', cpu=0, highmem=0)
    relay(registry, 'b', 'i2', site='B', cpu=1, highmem=0)
    dispatcher = Dispatcher()
    entries = {'a-cpu': Entry('cpu', 0, 0), 'b-cpu': Entry('cpu', 1, 1), 'b-highmem': Entry('highmem', 0, 0)}
    dispatcher.publish(Topology('server:3', dict(entries), checks=7))
    machine = publisher_on(registry, dispatcher)
    received(monkeypatch, signal.SIGUSR1)
    with caplog.at_level('INFO', logger='hypershell.cluster'):
        assert machine.wait() is TopologyPublisherState.DRAIN
        assert machine.drain() is TopologyPublisherState.DRAIN
        assert dispatcher.published.retired == frozenset()  # Every beat so far came before the signal.
        relay(registry, 'a', 'i1', cpu=0, highmem=0)
        relay(registry, 'b', 'i2', site='B', cpu=1, highmem=0)
        assert machine.drain() is TopologyPublisherState.DRAIN
        published = dispatcher.published
        assert (published.version, dict(published.entries), published.checks) == ('server:3', entries, 7)
        assert published.retired == frozenset({'a-cpu', 'a-highmem'})
        assert reply(dispatcher, 'a-cpu', 'a-highmem')['retired'] is True
        assert 'retired' not in reply(dispatcher, 'b-cpu', 'b-highmem')
        assert machine.drain() is TopologyPublisherState.DRAIN
        assert dispatcher.published is published  # Nothing new to name: not published again.
        relay(registry, 'b', 'i2', site='B', cpu=0, highmem=0)  # Its site client has finished.
        assert machine.drain() is TopologyPublisherState.DRAIN
    published = dispatcher.published
    assert (published.version, dict(published.entries), published.checks) == ('server:3', entries, 7)
    assert published.retired == frozenset({'a-cpu', 'a-highmem', 'b-cpu', 'b-highmem'})
    notes = [r.getMessage() for r in caplog.records if 'retired at site' in r.getMessage()]
    assert notes == ['Relay i1 on h-a retired at site A (no site client while the server drains)',
                     'Relay i2 on h-b retired at site B (no site client while the server drains)']


@mark.unit
@mark.parametrize('policy', ['fixed', 'dynamic'])
@mark.parametrize('during', [pytest.param(False, id='no-signal'), pytest.param(True, id='signal-during-read')])
def test_a_signal_during_the_check_publishes_no_new_version(monkeypatch: MonkeyPatch, policy: str,
                                                            during: bool) -> None:
    """A check that changed the plan publishes a new version only if the signal has not come meanwhile; else it drains."""
    monkeypatch.setattr(topology_module, 'DRAIN_INTERVAL', 0)
    monkeypatch.setattr(hypershell.core.signal, 'RECEIVED', None)
    registry = SiteRegistry()
    registry.record('r2-default', site='A', zone='default', bounds=Bounds(min=0, max=3, init=2), clients=0,
                    host='h-r2', instance='i2')
    dispatcher = Dispatcher()
    dispatcher.publish(Topology('server:1', {}, checks=1))

    def read_zone_loads(*args, **kwargs) -> Dict[str, Any]:
        if during:
            received(monkeypatch, signal.SIGUSR1)
        return {}

    monkeypatch.setattr(topology_module, 'read_zone_loads', read_zone_loads)
    machine = TopologyPublisher(dispatcher, registry, policy=policy, period=3600, scheduler_group=lambda: 0)
    machine.published, machine.topology, machine.count = {}, dispatcher.published, 1
    assert machine.check() is TopologyPublisherState.PUBLISH
    assert machine.pending  # The new relay's init clients are planned.
    if not during:
        assert machine.publish() is TopologyPublisherState.WAIT
        assert dispatcher.published.version.endswith(':2') and dispatcher.published.entries
        return
    assert machine.publish() is TopologyPublisherState.DRAIN
    assert machine.signalled and machine.pending is None and machine.count == 1
    assert machine.drain() is TopologyPublisherState.DRAIN
    published = dispatcher.published
    assert (published.version, dict(published.entries)) == ('server:1', {})


@mark.unit
def test_drain_publishes_nothing_before_the_first_topology(monkeypatch: MonkeyPatch) -> None:
    """With nothing published yet, a pass has no plan to mark and publishes nothing."""
    monkeypatch.setattr(topology_module, 'DRAIN_INTERVAL', 0)
    registry = SiteRegistry()
    relay(registry, 'a', 'i1', cpu=0)
    dispatcher = Dispatcher()
    machine = publisher_on(registry, dispatcher)
    received(monkeypatch, signal.SIGUSR1)
    assert machine.drain() is TopologyPublisherState.DRAIN
    assert dispatcher.published is None


@mark.unit
def test_drain_ends_only_when_halted(monkeypatch: MonkeyPatch) -> None:
    """The draining publisher's thread keeps passing until it is halted, then ends within one pass."""
    registry = SiteRegistry()
    dispatcher = Dispatcher()
    dispatcher.publish(Topology('server:0', {}))
    received(monkeypatch, signal.SIGUSR1)
    thread = TopologyPublisherThread(dispatcher, registry, policy='fixed', period=3600)
    thread.machine.state = TopologyPublisherState.WAIT
    thread.start()
    time.sleep(1.5)
    assert thread.is_alive() and thread.machine.state is TopologyPublisherState.DRAIN
    started = time.monotonic()
    thread.machine.halt()
    thread.join(timeout=5)
    assert not thread.is_alive() and time.monotonic() - started < 3


def start_relay(site: Path, port: int, env: Optional[Dict[str, str]] = None,
                launcher: str = 'true') -> Tuple[subprocess.Popen, Path]:
    """Start `hs relay` against the server on loopback `port`, in its own session and site.

    Its one site client is launched through `launcher`, by default `true`, which exits at once: the
    relay never holds a site client.
    """
    relay_site = site / 'relay-site'
    relay_site.mkdir(exist_ok=True)
    log_path = site / 'relay.log'
    env = {**hs_env(), 'HYPERSHELL_SITE': str(relay_site), 'HYPERSHELL_RELAY_UPSTREAM_AUTH': AUTH, **(env or {})}
    env.pop('HYPERSHELL_DATABASE_FILE', None)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((ADDRESS, 0))
        local_port = sock.getsockname()[1]
    with open(log_path, mode='w') as stream:
        proc = subprocess.Popen([HS, 'relay', '--bind', ADDRESS, '--port', str(local_port), '-H', ADDRESS,
                                 '-p', str(port), '--no-tls', '-N', '1', '--launcher', launcher],
                                cwd=relay_site, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=stream, start_new_session=True)
    return proc, log_path


@mark.integration
def test_server_with_an_idle_relay_retires_it_and_exits(temp_site: Path) -> None:
    """A relay with no site client is retired after its next beat and ends 0; the server exits 0 within its bound."""
    site = Path(temp_site)
    server, server_log, port = start_server(site)
    relay_proc = None
    try:
        relay_proc, relay_log = start_relay(site, port)
        assert until(lambda: '(1 relay identities)' in server_log.read_text() or relay_proc.poll() is not None), \
            server_log.read_text()[-4000:] + relay_log.read_text()[-4000:]
        assert relay_proc.poll() is None, relay_log.read_text()[-4000:]
        status, elapsed = signal_and_wait(server, signal.SIGUSR1, server_log)
        relay_status = relay_proc.wait(timeout=EXIT_TIMEOUT)
    finally:
        kill_group(server)
        if relay_proc is not None:
            kill_group(relay_proc)
    server_text, relay_text = server_log.read_text(), relay_log.read_text()
    assert status == exit_status.success, server_text[-4000:]
    assert relay_status == exit_status.success, relay_text[-4000:]
    assert elapsed <= 2 * RELAY_HEARTRATE + DRAIN_ALLOWANCE, f'{elapsed:.1f}s\n' + server_text[-4000:]
    assert 'Autoscale stop (SIGUSR1: publishing no new targets)' in server_text
    assert '(no site client while the server drains)' in server_text
    assert 'No relay ever connected' not in server_text
    assert 'Upstream heartbeat - final' in relay_text


STARTING_HEARTRATE: Final[float] = 4
"""Seconds between the relay's beats upstream in the test of a site client still starting at the signal."""

STARTING_DELAY: Final[float] = 6
"""Seconds that site client waits before it starts: past the relay's next beat, and past its retirement before."""

SIGNAL_AFTER_LAUNCH: Final[float] = 0.5
"""Seconds from the relay's launch to the signal: well before its next beat reports the client."""


def relay_beats(log_path: Path) -> int:
    """The number of beats the relay has sent upstream, as its log shows (at TRACE)."""
    return log_path.read_text().count('Upstream heartbeat - running')


def task_states(site: Path) -> List[Tuple[Optional[int], Optional[str]]]:
    """Every task in the site's database: its exit status and completion time."""
    with sqlite3.connect(site / 'local.db') as db:
        return db.execute('SELECT exit_status, completion_time FROM task').fetchall()


@mark.integration
def test_server_drains_a_relay_whose_site_client_is_still_starting(temp_site: Path) -> None:
    """
    A relay launched a site client just before the signal and has not beaten since: it is not retired as idle.

    Its next beat reports the client, which starts, runs the task staged for it, is told to shut down
    and exits 0; the relay and the server then exit 0 and the relay's rows are disconnected, not evicted.
    """
    site = Path(temp_site)
    hs(site, 'submit', 'sleep', '1')
    server, server_log, port = start_server(site)
    wrapper = site / 'late.sh'
    wrapper.write_text(LATE_WRAPPER)
    relay_proc = None
    try:
        relay_proc, relay_log = start_relay(site, port, launcher=f'sh {wrapper}',
                                            env={'HYPERSHELL_RELAY_UPSTREAM_HEARTRATE': f'{STARTING_HEARTRATE:g}',
                                                 'LATE_DIR': str(site / 'launches'), 'LATE_FROM': '1',
                                                 'LATE_DELAY': f'{STARTING_DELAY:g}', 'LATE_FAIL': '', **TRACED})
        assert until(lambda: 'Autoscale adding client' in relay_log.read_text() or relay_proc.poll() is not None,
                     interval=0.05), server_log.read_text()[-4000:] + relay_log.read_text()[-4000:]
        assert relay_proc.poll() is None, relay_log.read_text()[-4000:]
        beats = relay_beats(relay_log)
        time.sleep(SIGNAL_AFTER_LAUNCH)
        assert relay_beats(relay_log) == beats, 'the relay beat again before the signal'
        status, elapsed = signal_and_wait(server, signal.SIGUSR1, server_log)
        relay_status = relay_proc.wait(timeout=EXIT_TIMEOUT)
    finally:
        kill_group(server)
        if relay_proc is not None:
            kill_group(relay_proc)
    server_text, relay_text = server_log.read_text(), relay_log.read_text()
    assert status == exit_status.success, server_text[-4000:]
    assert relay_status == exit_status.success, relay_text[-4000:]
    assert elapsed <= STARTING_DELAY + STARTING_HEARTRATE + DRAIN_ALLOWANCE, f'{elapsed:.1f}s\n' + server_text[-4000:]
    assert '(no site client while the server drains)' not in server_text, server_text[-4000:]
    assert 'Terminating site client' not in relay_text, relay_text[-4000:]
    assert launch_exits(site) == {1: 0}, relay_text[-4000:]
    assert task_states(site) == [(0, task_states(site)[0][1])] and task_states(site)[0][1] is not None
    rows = client_rows(site)
    assert rows and all(disconnected_at is not None and not evicted for _, disconnected_at, evicted in rows), rows


# --- After an idle period the signal is read at once ----------------------------------------------------
#
# An idle scheduler backs off up to the server's poll interval between reads of the signal, and the
# server tells its clients to shut down only once it has read it. The autoscaling cluster and server
# wake it once their autoscaler or publisher has stopped on the signal, and again on each pass while it
# has not yet ended, so a wake that lands between its read of the signal and its next back-off is not lost.


class FakeScheduler:
    """The server's scheduler thread: it ends at its `reads`-th wake, as a back-off ended by a wake reads the signal."""

    def __init__(self, reads: int = 1) -> None:
        self.reads = reads
        self.wakes: List[bool] = []  # Whether the signal had been received at each wake
        self.machine = self

    def wake(self) -> None:
        self.wakes.append(hypershell.core.signal.check_signal() in (signal.SIGUSR1, signal.SIGUSR2))

    def is_alive(self) -> bool:
        return len(self.wakes) < self.reads


class FakeServer:
    """A server that lives until its scheduler ends, or for `passes` reads of `is_alive` (its back-off running out)."""

    def __init__(self, scheduler: Optional[FakeScheduler], passes: int = 40) -> None:
        self.scheduler = scheduler
        self.passes = passes
        self.heartmonitor = SimpleNamespace(machine=SimpleNamespace(startup_phase=False))
        self.ran_out = False

    def start(self) -> None:
        pass

    def wait_scheduling(self) -> None:
        pass

    def is_alive(self) -> bool:
        self.passes -= 1
        self.ran_out = self.passes < 0
        return not self.ran_out and (self.scheduler is None or self.scheduler.is_alive())

    def join(self, timeout: Optional[float] = None) -> None:
        pass

    def stop(self, wait: bool = False, timeout: Optional[float] = None, **options: Any) -> None:
        pytest.fail('the server is stopped outright')


def ended(machine: Any = None) -> SimpleNamespace:
    """A thread stand-in that has ended (its `machine`, if any, kept)."""
    return SimpleNamespace(machine=machine, start=lambda: None, is_alive=lambda: False,
                           join=lambda timeout=None: None, stop=lambda wait=False, timeout=None: None)


def idle_cluster(server: FakeServer) -> AutoScalingCluster:
    """An autoscaling cluster whose autoscaler has ended with no client launched, over `server`."""
    cluster = AutoScalingCluster(launcher='false', bind=(ADDRESS, free_port()))
    cluster.autoscaler = ended(cluster.autoscaler.machine)
    cluster.server = server
    return cluster


def idle_server(server: FakeServer, signalled: bool = True) -> AutoScalingServer:
    """An autoscaling server over `server` whose publisher is draining (`signalled`) or still planning."""
    autoscaling = AutoScalingServer(address=(ADDRESS, free_port()))
    machine = SimpleNamespace(signalled=signalled, halt=lambda: None)
    autoscaling.publisher = SimpleNamespace(machine=machine, start=lambda: None, is_alive=lambda: True,
                                            join=lambda timeout=None: None, stop=lambda wait=False, timeout=None: None)
    autoscaling.server = server
    return autoscaling


@mark.unit
class TestSchedulerWoken:
    """Once the autoscaler or publisher has stopped on the signal, the server's scheduler is woken until it ends."""

    @mark.parametrize('signum', DRAIN_SIGNALS)
    def test_the_cluster_wakes_its_scheduler_on_the_signal(self, monkeypatch: MonkeyPatch, signum: int) -> None:
        received(monkeypatch, signum)
        server = FakeServer(FakeScheduler())
        idle_cluster(server).run_with_exceptions()
        assert server.scheduler.wakes == [True] and not server.ran_out

    def test_the_cluster_wakes_again_until_the_scheduler_ends(self, monkeypatch: MonkeyPatch) -> None:
        """A wake that lands between the scheduler's read of the signal and its read of new demand is missed."""
        received(monkeypatch, signal.SIGUSR1)
        server = FakeServer(FakeScheduler(reads=3))
        idle_cluster(server).run_with_exceptions()
        assert server.scheduler.wakes == [True, True, True] and not server.ran_out

    def test_the_cluster_wakes_nothing_before_the_signal(self, no_signal) -> None:
        server = FakeServer(FakeScheduler(), passes=5)
        cluster = idle_cluster(server)
        cluster.wake_scheduler()
        assert server.scheduler.wakes == []

    def test_the_cluster_with_no_scheduler_wakes_nothing(self, monkeypatch: MonkeyPatch) -> None:
        received(monkeypatch, signal.SIGUSR1)
        idle_cluster(FakeServer(None)).wake_scheduler()

    @mark.parametrize('signum', DRAIN_SIGNALS)
    def test_the_server_wakes_its_scheduler_on_the_signal(self, monkeypatch: MonkeyPatch, signum: int) -> None:
        received(monkeypatch, signum)
        server = FakeServer(FakeScheduler())
        idle_server(server).run_with_exceptions()
        assert server.scheduler.wakes == [True] and not server.ran_out

    def test_the_server_wakes_again_until_the_scheduler_ends(self, monkeypatch: MonkeyPatch) -> None:
        received(monkeypatch, signal.SIGUSR1)
        server = FakeServer(FakeScheduler(reads=3))
        idle_server(server).run_with_exceptions()
        assert server.scheduler.wakes == [True, True, True] and not server.ran_out

    def test_the_server_wakes_nothing_before_the_publisher_stops(self, monkeypatch: MonkeyPatch) -> None:
        """The publisher has not yet read the signal: it is still publishing, so the scheduler is left to it."""
        received(monkeypatch, signal.SIGUSR1)
        server = FakeServer(FakeScheduler())
        idle_server(server, signalled=False).wake_scheduler()
        assert server.scheduler.wakes == []

    def test_the_server_wakes_nothing_before_the_signal(self, no_signal) -> None:
        server = FakeServer(FakeScheduler())
        idle_server(server).wake_scheduler()
        assert server.scheduler.wakes == []


IDLE_POLL: Final[float] = 12
"""Seconds of the server's poll (`-Q`) in the tests that signal after an idle period.

An idle scheduler's back-off doubles from half a second up to the poll, so its first full one starts
after 15 seconds of idle, longer than the poll. Each of these tests signals just after a full back-off
has started, when the scheduler would next read the signal a whole poll later.
"""

IDLE_BOUND: Final[float] = IDLE_POLL * 2 / 3
"""Seconds within which a process signalled just after a full back-off started must exit: well inside one poll.

Without the wake it exits only after that back-off, a whole poll later; with it, within a few seconds
(the idle relay's own shutdown takes the longest, about four).
"""

TRACED: Final[Dict[str, str]] = {'HYPERSHELL_LOGGING_LEVEL': 'TRACE'}
"""Environment of a process whose scheduler's back-offs the test reads from its log."""


def back_offs(log_path: Path) -> int:
    """The number of full back-offs the scheduler has started, as its log shows."""
    return log_path.read_text().count(f'backing off {IDLE_POLL:g} seconds')


def signal_in_back_off(proc: subprocess.Popen, log_path: Path, signum: int = signal.SIGUSR1) -> Tuple[int, float]:
    """Wait for the scheduler to start a new full back-off, then send `signum`; return the exit status and seconds."""
    seen = back_offs(log_path)
    assert until(lambda: back_offs(log_path) > seen, interval=0.05), log_path.read_text()[-4000:]
    return signal_and_wait(proc, signum, log_path)


@mark.integration
def test_idle_cluster_with_a_client_drains_at_once(temp_site: Path) -> None:
    """One client connected and idle past the poll: on the signal it is told to shut down at once, and both exit 0."""
    site = Path(temp_site)
    proc, log_path = start_cluster(site, '-I', '1', '-T', '300', '-Q', f'{IDLE_POLL:g}', env=TRACED)
    try:
        assert until(lambda: 'Autoscale adding client' in log_path.read_text()), log_path.read_text()[-4000:]
        assert until(lambda: len(client_rows(site)) == 1), log_path.read_text()[-4000:]
        status, elapsed = signal_in_back_off(proc, log_path)
    finally:
        kill_group(proc)
    log_text = log_path.read_text()
    assert status == exit_status.success, log_text[-4000:]
    assert elapsed <= IDLE_BOUND, f'{elapsed:.1f}s\n' + log_text[-4000:]
    [pid] = re.findall(r'Autoscale adding client \((\d+), zone: default\)', log_text)
    assert f'Autoscale client disconnected ({pid})' in log_text
    assert 'exited with status' not in log_text and 'still running after' not in log_text
    [(_, disconnected_at, evicted)] = client_rows(site)
    assert disconnected_at is not None and not evicted


@mark.integration
def test_idle_cluster_whose_client_left_exits_at_once(temp_site: Path) -> None:
    """A client that connected and idled out, then a full back-off: on the signal the cluster exits 0 at once."""
    site = Path(temp_site)
    proc, log_path = start_cluster(site, '-I', '1', '-T', '2', '-Q', f'{IDLE_POLL:g}', env=TRACED)
    try:
        assert until(lambda: 'Autoscale client disconnected' in log_path.read_text()), log_path.read_text()[-4000:]
        status, elapsed = signal_in_back_off(proc, log_path)
    finally:
        kill_group(proc)
    log_text = log_path.read_text()
    assert status == exit_status.success, log_text[-4000:]
    assert elapsed <= IDLE_BOUND, f'{elapsed:.1f}s\n' + log_text[-4000:]
    assert 'No client ever connected' not in log_text
    [(_, disconnected_at, evicted)] = client_rows(site)
    assert disconnected_at is not None and not evicted


IDLE_RELAY_HEARTRATE: Final[float] = 1
"""Seconds between the idle relay's beats upstream in the test after an idle period, so its retirement is quick."""


@mark.integration
def test_idle_server_with_an_idle_relay_exits_at_once(temp_site: Path) -> None:
    """A relay with no site client, then a full back-off: on the signal the relay is retired and both exit 0 at once."""
    site = Path(temp_site)
    server, server_log, port = start_server(site, '-Q', f'{IDLE_POLL:g}', env=TRACED)
    relay_proc = None
    try:
        relay_proc, relay_log = start_relay(site, port,
                                            env={'HYPERSHELL_RELAY_UPSTREAM_HEARTRATE': f'{IDLE_RELAY_HEARTRATE:g}'})
        assert until(lambda: '(1 relay identities)' in server_log.read_text() or relay_proc.poll() is not None), \
            server_log.read_text()[-4000:] + relay_log.read_text()[-4000:]
        assert relay_proc.poll() is None, relay_log.read_text()[-4000:]
        status, elapsed = signal_in_back_off(server, server_log)
        relay_status = relay_proc.wait(timeout=EXIT_TIMEOUT)
    finally:
        kill_group(server)
        if relay_proc is not None:
            kill_group(relay_proc)
    server_text, relay_text = server_log.read_text(), relay_log.read_text()
    assert status == exit_status.success, server_text[-4000:]
    assert relay_status == exit_status.success, relay_text[-4000:]
    assert elapsed <= IDLE_BOUND, f'{elapsed:.1f}s\n' + server_text[-4000:]
    assert '(no site client while the server drains)' in server_text
    assert 'Upstream heartbeat - final' in relay_text
