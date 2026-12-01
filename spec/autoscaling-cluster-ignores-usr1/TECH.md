---
slug: autoscaling-cluster-ignores-usr1
title: SIGUSR1 drains an autoscaling cluster or server and ends the process
kind: fix
appetite: small
status: blocked
branch: fix/autoscaling-cluster-ignores-usr1
base: develop
current_phase: done
last_updated: '2026-12-01'
phases:
- id: P1
  name: 'Autoscaling cluster: stop launching on the signal, join the server, wait
    for launched clients'
  status: done
  satisfies:
  - R1
  - R3
  - R5
  - R7
  - R8
  depends_on: []
  parallel: false
  hammerable: false
  hill: uphill
  verify: uv run pytest -v tests/test_autoscale_drain.py tests/test_autoscale.py tests/test_autoscale_failed_launches.py
    && uv run sphinx-build -W -q docs docs/_build
- id: P2
  name: Autoscaling cluster with no client connected ends on the signal (C2)
  status: done
  satisfies:
  - R3
  - R4
  - R5
  - R7
  - R8
  depends_on:
  - P1
  parallel: false
  hammerable: false
  hill: uphill
  verify: uv run pytest -v tests/test_autoscale_drain.py tests/test_autoscale_failed_launches.py
    tests/test_server_fsm.py
- id: P3
  name: 'Autoscaling server: stop publishing on the signal, join the server, end with
    no relay'
  status: done
  satisfies:
  - R2
  - R3
  - R4
  - R7
  - R8
  depends_on:
  - P2
  parallel: false
  hammerable: false
  hill: uphill
  verify: uv run pytest -v tests/test_autoscale_drain.py tests/test_topology_server.py
    && uv run sphinx-build -W -q docs docs/_build
- id: P4
  name: Idle relays are retired once the server drains (C1)
  status: done
  satisfies:
  - R6
  - R7
  - R8
  depends_on:
  - P3
  parallel: false
  hammerable: false
  hill: uphill
  verify: uv run pytest -v tests/test_autoscale_drain.py tests/test_topology_server.py
    tests/test_relay_fsm.py && uv run sphinx-build -W -q docs docs/_build
review:
  last_reviewed_commit: 797a27ea
  verdict: changes-requested
  blocked_reason: 'review cycle 5: F1 (relay launches after its first post-signal
    beat); fifth and last authorized cycle, maintainer''s call'
  cycle: 5
---
# TECH.md — SIGUSR1 drains an autoscaling cluster or server and ends the process

The **context engine and finite-state machine** for building this fix. The YAML frontmatter above
is the resume ground-truth (read it with
`uv run python .agents/factory/bin/next_phase.py spec/autoscaling-cluster-ignores-usr1/TECH.md`);
the per-phase checklists below are the work. `hs-build` executes the next actionable phase, runs
its `verify:` command, updates state via `uv run python .agents/factory/bin/set_phase.py …`, and
makes one atomic code+state commit.

- **Vision / requirements (locked):** [`GOAL.md`](GOAL.md) — R-IDs are the contract.
- **Authoritative design:** [`PLAN.md`](PLAN.md).
- **Backing research:** [`research/00-digest.md`](research/00-digest.md) + two briefs.

**Gate before build.** GOAL C1 to C4 were ruled by the foreman before build (b5bcaae8), all as proposed; R7 names one `relay.heartrate` period. The rest of this paragraph is the planning note. P1 does not depend on any of them
except C3 (its last step, the wait for launched clients); P2 is C2; P4 is C1; the docs wording of
the bound is C4. A ruling other than the GOAL's proposal amends that phase here before it is built.

**Cherry-pick to 2.9.1.** This branch is cherry-picked onto `master` (tag `2.9.0`). Keep every edit
inside the regions PLAN §4 names as unchanged since `2.9.0`; do not touch the `output` parameter
lines of `cluster/remote.py`, and put new tests in the new file `tests/test_autoscale_drain.py`.
Review cycle 1 adds `server.py` (the hold) and `cluster/launch.py` (a launch counter); both hunks
apply to `2.9.0` (checked against a `git archive 2.9.0` tree). Review cycle 2 adds a failed-exit
counter beside it in `cluster/launch.py`; the whole diff still applies there, offsets only. Review
cycle 3 (the fourth build cycle) calls `Scheduler.wake()`, which `2.9.0` already has, from the two
wrappers only; the whole diff still applies there. Review cycle 4 (the fifth build cycle) numbers
the registry's beats in `core/topology.py`, unchanged since `2.9.0`; the whole diff still applies.

## Frontmatter field reference

- `status` (top): `planned | in_progress | blocked | in_review | done`
- `appetite`: `small | big` — caps phase count and build-iteration budget (circuit breaker).
- phase `status`: `pending | in_progress | done | blocked`
- `satisfies`: GOAL R-IDs this phase delivers (traceability anchor for `hs-review`).
- `depends_on`: phase ids that must be `done` first.
- `parallel`: false throughout: every phase edits `cluster/remote.py` or `cluster/topology.py` and
  the one new test file.
- `hammerable`: false throughout: each phase is a correctness phase.
- `hill`: `uphill` → `crest` → `downhill`.
- `attempts`: durable failed-verify counter, bumped by `set_phase.py --phase P<n> --record-attempt`.
- `verify`: the exact command that proves the phase.
- `review.cycle`: completed review passes.

## Conventions (apply to every phase)

- Commit conventions, code style, and load-bearing invariants come from
  [`AGENTS.md`](../../AGENTS.md). Invariants touched: §5, §6, §8, §11, §12
  ([`.agents/factory/invariants.md`](../../.agents/factory/invariants.md)).
- One phase per `hs-build` invocation; one atomic commit with the code and the `TECH.md` state
  change, subject `[fix] Build autoscaling-cluster-ignores-usr1 P<n>: …`. **No `Co-Authored-By`.**
- No command-line change (CLI ruling, 2026-11-29). If one starts to look necessary, STOP and raise
  it with the foreman; do not build it.
- Never `reset_signal()`. Tests that set `signal.RECEIVED` restore it (monkeypatch), as
  `tests/test_relay_fsm.py` does.
- Integration tests bind loopback (`127.0.0.1`) and pick a free port; child processes run in their
  own session and are killed in `finally`.

---

## Phase P1 — Autoscaling cluster: stop launching on the signal, join the server, wait for launched clients
**Satisfies:** R1, R3, R5, R7 (cluster part), R8 (cluster with a client) · **Depends on:** —
**Goal:** SIGUSR1 to an autoscaling cluster with a client connected ends the process with exit 0
once the client has drained and its process has exited (PLAN 2.1, 2.2).

- [x] `AutoScaler`: `signalled` flag; signal poll at the top of `init`, `wait`, `check`, `scale`;
      one INFO line; FINAL. Never reset the signal.
- [x] `AutoScalingCluster.run_with_exceptions`: bounded join loop over autoscaler and server; the
      failed-launches path first and unchanged; stop the autoscaler once the server has ended;
      `server.join()`.
- [x] `cluster/watch.py`: a helper that waits for launched processes up to a total bound,
      recording each exit (INFO on 0, WARNING with pid, zone, status otherwise) and warning by pid
      for one still running; used by the cluster after `server.join()` with `LAUNCHED_EXIT_WAIT`
      (5 s). Never terminates one (C3).
- [x] `docs/_include/signals.rst`: the cluster paragraph and bound (PLAN 2.6), `.. versionchanged:: 2.9.1`.
- [x] `tests/test_autoscale_drain.py`: unit tests for the four signal polls (nothing launched,
      `signalled` set, `exhausted` not set); integration test — autoscaling cluster on loopback with
      one real client and one short task, SIGUSR1 after it completes: exit 0 within the bound,
      client row disconnected and not evicted, launched process exited 0.
- **Verify:** `uv run pytest -v tests/test_autoscale_drain.py tests/test_autoscale.py tests/test_autoscale_failed_launches.py && uv run sphinx-build -W -q docs docs/_build`;
  CLI drive: research 01 probe 1 in a `temp_site`.
- **Touches:** `src/hypershell/cluster/remote.py`, `src/hypershell/cluster/watch.py`,
  `docs/_include/signals.rst`, `tests/test_autoscale_drain.py`.
- **Build notes (2026-11-29):**
  - The wait for launched clients runs only after a drain (the autoscaler saw SIGUSR1/SIGUSR2,
    `AutoScaler.stop_signalled()`), not after every server end. The relay's site cluster is an
    `AutoScalingCluster` and its stop path never sets the signal (relay carve-out), so it keeps its
    2.9.0 shutdown timing exactly.
  - `watch.wait_exits` is a new, generic bounded poll; `watch_launched`'s own final (untimed) wait
    for `RemoteCluster` is left as it is, so non-autoscaling clusters are unchanged. Each exit is
    recorded through `LaunchActuator.clean()` (its existing INFO/WARNING lines), and a client still
    running gets one WARNING naming pid and zone.
  - CLI drive (research 01 probe 1, throwaway site, `-I 1 -Y 1 --launcher env`, two `sleep 1`
    tasks completed): exit 0, **1.9 s** from SIGUSR1 to exit; the client row has `disconnected_at`
    and `evicted = 0`; the log shows `Autoscale stop (SIGUSR1: launching no more clients)` and
    `Autoscale client disconnected (<pid>)`.
- **Review cycle 1, F2 remediation (2026-11-29):**
  - [x] `docs/_include/signals.rst`: the bound's first term is the longest remaining work of any one
        client, the sum of the tasks it holds and has staged, each capped by `-W`, as amended R7
        reads (REVIEW F2). The other terms are kept.
  - Measured: `-b 5 -N 1`, five `sleep 4`, SIGUSR1 1.5 s into the first: exit 0 after **18.8 s**,
    inside the restated bound (20 s of held work plus the allowance); the old text said ~14 s.

## Phase P2 — Autoscaling cluster with no client connected ends on the signal (C2)
**Satisfies:** R4 (cluster), R8 (cluster with none connected) · **Depends on:** P1
**Goal:** a signalled cluster whose server never received a heartbeat, and with no launched client
still running, stops its server and exits 0 (PLAN 2.3).

- [x] In the P1 join loop, after the signal: when the autoscaler is halted, `actuator.clean()`
      leaves no client running and `server.heartmonitor.machine.startup_phase` is true,
      `server.stop(wait=True)`; log one DEBUG line as the relay does ("No client ever connected").
- [x] Tests: `-I 0`, no task, SIGUSR1 → exit 0 within 10 s; a launched client still in
      `--delay-start` at the signal → it registers, drains, the cluster exits 0; a cluster whose
      client connected and left before the signal → exit 0 without the stop (server ends itself).
- **Verify:** `uv run pytest -v tests/test_autoscale_drain.py tests/test_autoscale_failed_launches.py`;
  CLI drive: research 01 probe 2.
- **Touches:** `src/hypershell/cluster/remote.py`, `tests/test_autoscale_drain.py`.
- **Build notes (2026-11-29):**
  - The no-client stop is `server.stop(wait=True, leave_input=True)`, as the failed-launches path
    does, not plain `wait=True`: a cluster reading input from a producer that stays open would
    otherwise hold the stop on that read forever. Committed tasks are kept; by then the submitter
    has normally finished, and the log shows the same `Stopping (loader: input left unread)` line as
    the failed-launches exit.
  - The rule is `AutoScalingCluster.never_connected()`; it reads the signal itself, so it also holds
    for an autoscaler that ended for another reason before the signal arrived.
  - CLI drive (research 01 probe 2, `-I 0`, no task): exit 0, **2.5 s** from SIGUSR1 to exit, the
    log shows `No client ever connected - stopping server`.
- **Review cycle 1, F1 remediation (2026-11-29)** — a client launched before the signal and still
  starting was abandoned once another client had connected and left (REVIEW F1; maintainer's ruling
  in GOAL *Clarifications*: a minimal hold in `server.py`).
  - [x] `server.py`: `HeartMonitor.hold`, a callable, `None` by default; `switch_mode` does not go to
        FINAL for want of clients while it returns true. It is read only on that branch, so with no
        hold every mode is exactly as before (diff: 2 lines added, 1 changed).
  - [x] `cluster/launch.py`: `LaunchActuator.started` counts every process it started, cleaned or not.
  - [x] `cluster/remote.py`: `AutoScalingCluster` sets `holds_server` as the hold at construction.
        It is false until the process has received SIGUSR1 or SIGUSR2 (so the relay's site cluster,
        whose drain never sets the signal, is untouched), and false once no launched process is
        running; otherwise it is true while the server has seen fewer clients
        (`client_registrations()`, rows stamped with this process's id) than the cluster started.
        A database found locked holds until the next read; any other error is raised.
  - [x] `docs/_include/signals.rst`: one sentence that a client still starting is waited for.
  - [x] Tests: unit, the heart monitor with no hold ends and switches as before, a hold keeps it
        from ending only while true and is read only on that branch, and the predicate's cases;
        integration (launcher wrapper delaying launch 2): the reviewer's repro (first client idled
        out, second 10 s late), a busy client beside a late one (`-X 2 -Y 2`), and a late launch
        that exits 7 without registering (the hold releases, the cluster exits 0).
- **As built (F1):**
  - The hold is installed up front, not after the signal: the server's scheduler can end and its
    heart monitor reach FINAL before the cluster thread sees the autoscaler stop, so a hold set
    later would race. The predicate reads the signal itself.
  - "Registered" is a count, not per process: a launched process cannot be matched to its client's
    id. A client launched by this cluster is taken to have registered once registrations reach
    the number started; the cluster's key is a fresh random secret, so no outside client counts.
    The conservative side is kept: while some launched process may not have registered and is
    running, the server is held, at most until that process exits.
  - The late client registers on its first heartbeat, its first request is answered with the
    shutdown (dispatch already finishing), it disconnects, and the heart monitor ends at its next
    turn. A late process that exits without registering releases the hold within one heartbeat
    read (`DEFAULT_REMOTE_TIMEOUT`, 2 s).
  - `hs server --autoscaling` needs no hold: the server launches no relay, so it has no relay
    "launched and not yet registered" to wait for; a relay started by someone else reconnects with
    backoff and is outside the drain. Relay site clients are held by their relay's registration.
  - Measured (probe, signal → exit): reviewer repro (`-I 1 -X 1 -Y 1 -P 1 -T 2`, launch 2 delayed
    10 s, SIGUSR1 ~1 s after it): **10.7 s**, exit 0, late client exit 0, both rows disconnected,
    not evicted. Busy + late (`-X 2 -Y 2`, one `sleep 4`): **11.1 s**, both clients exit 0, the task
    succeeded. Integration tests: 15.3 s, 13.6 s and 10.0 s wall each.
- **Review cycle 2, F1 remediation (2026-11-30)** — after a launch that exited non-zero, the hold
  outlived every registration (REVIEW F1; maintainer's ruling in GOAL *Clarifications*, 2026-11-30:
  discount failed exits).
  - [x] `cluster/launch.py`: `LaunchActuator.failed` counts each process `clean()` drops after a
        non-zero exit, at the point that already warns about it; it is added after the process has
        left `clients`.
  - [x] `cluster/remote.py`: `holds_server` is true only after the signal, while a launched process
        is running, and while `client_registrations()` is fewer than `started` less the launches
        that exited non-zero (`failed`, plus any listed process that has exited non-zero but is not
        yet cleaned). A launch that exited 0 still counts. The locked-database rule is unchanged.
  - [x] Tests: unit — the reviewer's state (launch 1 exited 7, launch 2 registered and running)
        gives False, whether launch 1 is still listed or already cleaned; a failed launch beside one
        still starting still holds until it registers; a launch that exited 0 still counts; the
        actuator counts each failed exit once. Integration — the reviewer's repro (`--autoscaling
        fixed -P 1 -I 1 -X 1 -Y 1`, launch 1 exits 7, launch 2 lingers 30 s after its client): exit 0
        with `still running after 5 seconds - left running` for launch 2.
- **As built (F1, cycle 2):**
  - No exit record existed to reuse: `AutoScaler.failures` is the failed-launches run, kept only
    with `failed_launches` above 0 and reset at each registration, and `clean()` dropped each exit
    after logging it. The counter sits in that one place, so no second path records exits.
  - `holds_server` runs on the heart monitor's thread while the autoscaler (before it ends) and the
    cluster (`never_connected`) may clean. It reads `failed` before it lists the processes, and
    `clean()` adds to `failed` only after the list is replaced, so a process is never counted twice;
    a race can only miss one, which keeps the hold (the conservative side).
  - Measured (signal → exit, integration tests): the repro exits 0 in **7.0 s** (the 5 s C3 wait
    plus the drain), against 32.0 s with the cycle-1 predicate on the same test. The late-client
    tests are unchanged: 11.7 s (reviewer repro), 8.4 s (beside a busy client), 5.4 s (late launch
    exits 7), 6.6 s (`--delay-start`).
- **Review cycle 3, F1 remediation (2026-11-30, a fourth cycle the maintainer authorized)** — after
  an idle period the drain waited out the scheduler's back-off, up to `server.poll` (REVIEW F1;
  maintainer's ruling in GOAL *Clarifications*, 2026-11-30: wake the scheduler, no `server.py` change).
  - [x] `cluster/remote.py`: `AutoScalingCluster.wake_scheduler()` calls the server's
        `scheduler.machine.wake()` once the autoscaler has ended and `stop_signalled()` holds, while
        the scheduler thread runs; the server join loop calls it on every pass, before its
        `WAKE_INTERVAL` join.
  - [x] Tests: unit (`TestSchedulerWoken`, fake server and scheduler) — the loop wakes the scheduler
        on SIGUSR1 and SIGUSR2, wakes it again until it ends, and wakes nothing before the signal or
        without a scheduler; integration, signalled just after a full back-off of `-Q 12` starts
        (read from the TRACE log, after 15 s of idle) — one idle connected client (review S3) and a
        client that idled out (S4): exit 0 within 8 s, rows disconnected, not evicted.
- **As built (F1, cycle 3):**
  - The wake is repeated, not sent once. `Dispatcher.wake()` bumps the generation, so a wake before
    the scheduler's wait still ends it, but one that lands between the scheduler's read of the
    signal (the top of `load_bundle`) and its read of the generation (`refills()`) is taken into
    that generation and the following back-off runs its full length. Repeating it each pass
    (0.5 s) while the scheduler thread is alive closes that window; once the scheduler reads the
    signal it ends, and the wakes stop. Nothing else waits on the dispatcher's `need` condition.
  - Gated on the autoscaler having stopped on the signal, read with `stop_signalled()` as
    `never_connected` and `wait_launched` do, so a fixed-policy autoscaler that ended before the
    signal still counts once it arrives. The relay's site cluster, whose drain never sets the
    signal, never wakes.
  - Measured (integration tests, signal → exit): one idle client **1.3 s**, client left **2.1 s**,
    against **12.5 s** and **12.2 s** on c6730628 (one full `-Q 12` back-off). Test wall 17 s and
    19 s each.

## Phase P3 — Autoscaling server: stop publishing on the signal, join the server, end with no relay
**Satisfies:** R2, R3, R4 (server), R7 (server part), R8 (server) · **Depends on:** P2
**Goal:** SIGUSR1 to `hs server --autoscaling` publishes nothing new, and the process exits 0 once
its relays are gone, or at once if none ever connected (PLAN 2.4).

- [x] `TopologyPublisher`: signal poll at the top of `wait` and `check`; one INFO line; FINAL
      (P4 replaces FINAL with DRAIN).
- [x] `AutoScalingServer.run_with_exceptions`: the P1/P2 loop shape, with the publisher in place of
      the autoscaler and no launched processes.
- [x] `docs/_include/signals.rst`: extend the paragraph to the autoscaling server.
- [x] Tests: unit — a signalled publisher neither plans nor publishes; integration — no relay,
      SIGUSR1 → exit 0 within 10 s.
- **Verify:** `uv run pytest -v tests/test_autoscale_drain.py tests/test_topology_server.py && uv run sphinx-build -W -q docs docs/_build`.
- **Touches:** `src/hypershell/cluster/topology.py`, `docs/_include/signals.rst`,
  `tests/test_autoscale_drain.py`.
- **Build notes (2026-11-29):**
  - The server's no-relay stop (`AutoScalingServer.never_connected()`) waits until the publisher
    itself has seen the signal (or ended), so it has stopped publishing before the server goes; the
    wrapper reads `check_signal()` itself, as the publisher's flag is the publisher thread's.
  - The wrapper's loop joins the publisher while it lives (a publisher failure is raised as
    before), else the server, in `WAKE_INTERVAL` steps. A publisher still alive once the server
    has ended is halted quietly if it was signalled (the drain is over), else stopped as before.
- **Review cycle 2, F2 remediation (2026-11-30)** — a signal that landed while `check()` read the
  zone loads let a changed plan be published under a new version (REVIEW F2).
  - [x] `TopologyPublisher.publish` reads the signal again before it makes a new version, as
        `AutoScaler.scale()` does before it launches; on the signal it drops the pending entries and
        goes to DRAIN, so the topology keeps its version and entries.
  - [x] Test: unit, fixed and dynamic, a new relay with `init=2` and the signal set inside a patched
        `read_zone_loads`: `check()` plans a change, `publish()` goes to DRAIN, and the published
        version and entries are unchanged after a drain pass; without the signal the same check
        publishes the next version.
- **Review cycle 3, F1 remediation (2026-11-30, a fourth cycle the maintainer authorized)** — the
  server drain after an idle period waited out the scheduler's back-off (REVIEW F1, S5).
  - [x] `cluster/topology.py`: `AutoScalingServer.wake_scheduler()` calls the server's
        `scheduler.machine.wake()` once `publisher_stopped()` (the signal received and the publisher
        drained on it, or ended), while the scheduler thread runs; the join loop calls it on every
        pass. `never_connected()` reads the same `publisher_stopped()` (no change in its rule).
  - [x] Tests: unit — the loop wakes on SIGUSR1 and SIGUSR2 and again until the scheduler ends, and
        wakes nothing while the publisher still plans or before the signal; integration (review
        S5-idle) — an idle relay (`relay.upstream.heartrate` 1 s), signalled just after a full
        `-Q 12` back-off starts: the relay is retired and exits 0, the server exits 0 within 8 s.
- **As built (F1, cycle 3):** the wake is repeated on each pass, as for the cluster (P2 note). The
  publisher is still in DRAIN after the signal, so the loop's pass is its `WAKE_INTERVAL` join.
  Measured: **4.3 s** signal → exit (three runs, 4.33–4.39 s; most of it the retired relay's own
  shutdown, unchanged with heartrate 1 s or 2 s), against **14.4 s** on c6730628.

## Phase P4 — Idle relays are retired once the server drains (C1)
**Satisfies:** R6, R7 (relay part), R8 (server with a relay) · **Depends on:** P3
**Goal:** a relay holding no site client at the signal ends through its retirement path, so the
server exits 0 within one relay heartbeat period plus 10 s (PLAN 2.5).

- [x] `TopologyPublisherState.DRAIN` with an `actions` entry: every period, snapshot the registry,
      find idle instances (every identity `clients == 0`; a record without an instance key stands
      alone), republish the last topology with the same version, entries and `checks`, and
      `retired` extended by their identities. Ends only by `halt()`.
- [x] `docs/_include/signals.rst`: the relay part of the bound (one `relay.heartrate` period).
- [x] Tests: unit — DRAIN retires exactly the idle instances, never part of one, and never changes
      version or entries; integration — `hs server --autoscaling` with an idle `hs relay`
      (`--launcher true`, as `tests/test_relay_fsm.py::start_relay`), SIGUSR1 to the server: the
      relay exits 0, then the server exits 0 within the bound.
- [x] If the retired relay does not exit 0, STOP and report to the foreman (a relay change is out
      of scope).
- **Verify:** `uv run pytest -v tests/test_autoscale_drain.py tests/test_topology_server.py tests/test_relay_fsm.py && uv run sphinx-build -W -q docs docs/_build`;
  CLI drive: research 02 probe.
- **Touches:** `src/hypershell/cluster/topology.py`, `docs/_include/signals.rst`,
  `tests/test_autoscale_drain.py`.
- **Build notes (2026-11-29) — amendment:**
  - **DRAIN passes every `DRAIN_INTERVAL` (1 s), not every autoscale period.** PLAN 2.5 said "the
    same `wait_check`"; with `hs server`'s default period of 60 s a relay that turns idle during the
    drain would wait up to a period to be named, a term R7's bound does not have. A pass is an
    in-memory registry snapshot, and the topology is republished only when the retired set grows,
    so the faster pass costs nothing on the wire. The first pass runs as soon as the signal is seen.
  - The pass builds on the dispatcher's published topology (the server publishes `:0` before the
    first check), keeps version, entries and `checks`, and keeps every identity once named;
    superseded relays (`retired_identities`) stay named as before. A new pure function,
    `idle_identities`, groups records per (site, instance); a record with no instance key stands
    alone. Each newly named relay is logged once at INFO, `Relay <instance> on <host> retired at
    site <site> (no site client while the server drains)`.
  - A signalled publisher still alive once the server ends is halted quietly (P3 note).
  - The retired relay exits 0 (integration test and CLI drive), so no relay change is needed. Its
    own log reads `Superseded at site … by a newer relay - retiring` (PLAN §5, cosmetic).
  - CLI drive (research 02 probe, one idle `hs relay --launcher true`): server exit 0 in **9.6 s and
    10.2 s** from SIGUSR1 (two runs; one `relay.heartrate` period), relay exit 0 at the same moment;
    with no relay, exit 0 in **1.6 s**.
  - Docs: `signals.rst` now names one `relay.heartrate` period in the bound, as R7 does.
- **Review cycle 4, F1 and F2 remediation (2026-12-01, a fifth cycle the maintainer authorized)** — a
  relay whose site client was still starting at the signal was retired as idle and its client
  killed (REVIEW F1; maintainer's ruling in GOAL *Clarifications*, 2026-11-30: retire as idle only
  on a beat received after the signal that still reports no site client); the docs named
  `relay.heartrate` (F2).
  - [x] `core/topology.py`: `SiteRegistry` numbers every advertisement it records (`SiteRecord.beat`,
        default 0) and keeps the count (`SiteRegistry.beats`). No change to what a record holds
        otherwise, to the heartbeat, or to `server.py`.
  - [x] `cluster/topology.py`: `idle_identities(records, after=0)` counts a record as idle only when
        its `beat` is above `after`; `TopologyPublisher.stop_signalled()` keeps the registry's count
        at the moment the publisher first sees the signal (`drained_after`), and `drain()` passes it.
        Everything else in the drain is unchanged: same version, entries and checks; an identity once
        named stays named; superseded and retiring relays are named as before.
  - [x] `docs/_include/signals.rst`: `relay.upstream.heartrate`; a relay is retired once a heartbeat
        after the signal reports no site client; the idle-relay term of the bound is two periods.
  - [x] Tests: unit — the registry numbers every beat; `idle_identities` with `after` (a relay heard
        only before, part of a relay heard since, a relay whose beat since reports a client); the
        drain does not retire a relay last heard before the signal, retires one whose beat since
        reports none, keeps one whose beat since reports a client until a later beat reports none,
        and retires a relay that registers after the signal on its beat. The existing drain test now
        beats its relays again after the signal (and puts the second relay at its own site, so the
        first is named for being idle, not for being superseded). Integration — the reviewer's
        repro, scaled down: `hs server --autoscaling -P 2`, `hs relay -N 1` through a wrapper that
        waits 6 s before the client, heartrate 4 s, one `sleep 1` task, SIGUSR1 0.5 s after
        `Autoscale adding client` with no relay beat in between (read from its TRACE log): not
        retired, the task completes (exit 0), the wrapper records 0, server and relay exit 0, rows
        disconnected, not evicted.
- **As built (F1, F2, cycle 4):**
  - The beat is a sequence number, not a time: the registry is written on the heart monitor's thread
    and read on the publisher's, and a count taken under the registry's lock orders them without
    reading a clock. The cut-off is the moment the publisher sees the signal (in `wait`, `check` or
    `publish`), up to a second after it arrives; a beat between the two is not counted, which only
    costs that relay one more beat.
  - A relay that launched a client before the signal reports it on its next beat (the launch follows
    the topology read after a beat), so it is never named idle while that client is starting or
    running; once the client has drained and exited, its next beat reports none and it is retired,
    which ends nothing still running. A relay that registers after the signal is named on its
    first beat.
  - **Bound (for the maintainer):** an idle relay now reports itself idle on its first beat after
    the signal, up to one `relay.upstream.heartrate` period later, and reads that it is retired
    only on its following beat (the topology read follows the beat at once, before the publisher's
    next pass can name it), so it learns of its retirement up to **two** periods after the signal,
    not one. GOAL R7 and C1 name one period. The docs state two; GOAL is not edited here. The
    integration test of an idle relay at the default heartrate (10 s) took 21.2 s signal to exit,
    over its former bound of one period plus the 10 s allowance (20 s), and is now bounded at two
    periods plus the allowance.
  - Measured: the scaled-down repro (integration test) exits 0 in 8.6–9.6 s from the signal (three
    runs, about 14–15 s wall each); on 3c7f0cbf it fails, the relay named retired within a second of
    the signal and the server out in 6.4 s with `Reverted 1 staged tasks never delivered`. CLI
    drive of the reviewer's exact repro (wrapper 20 s, `sleep 2`, SIGUSR1 3 s after the launch,
    default heartrate): server and relay exit 0 at 21.2 s, wrapper rc 0, the task exit 0, both
    rows disconnected and not evicted, no `retired … (no site client while the server drains)`.

---

## How `hs-build` drives this

1. `next_phase.py` prints the next actionable phase.
2. Pre-flight: clean tree, on `branch`, `base` reachable.
3. Execute every `[ ]` in the phase (consult `PLAN.md` / `research/` for detail).
4. Run the phase's `verify:` command — never advance on a checkbox alone.
5. Amend this file if reality diverges (note it in the commit body). STOP and escalate only on a
   `GOAL.md` contradiction.
6. Mark the phase `done`, advance `current_phase`, `--touch`; one `[fix]` commit; stop and report.
