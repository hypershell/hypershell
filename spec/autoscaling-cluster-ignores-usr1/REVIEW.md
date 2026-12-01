# REVIEW — SIGUSR1 stops an autoscaling cluster's or server's scheduling but not the process

> Adversarial QA by `hs-review`: a blind correctness pass against [`GOAL.md`](GOAL.md) and the
> AGENTS.md invariants only. Every finding cites an executed command.

- **Reviewed commit:** dea90e7a  ·  **Base:** develop  ·  **Date:** 2026-11-29
- **Verdict:** changes-requested
- **Cycle:** 1 of ≤3

## Verification run

- `tests/test_autoscale_drain.py` → 29 passed (59.6 s); autoscale, cluster, relay, signal, topology
  and zone-autoscale neighbours → 1397 passed, 1 skipped.
- `sphinx-build -q -E -W` → exit 0.
- CLI probes in throwaway sites (`hs cluster` with a launcher wrapper that delays the Nth launch and
  records each client's exit; `hs server --autoscaling` with `hs relay`, idle and busy).
- SIGTERM and SIGINT: identical to develop (cluster -15 → exit 4; server with relay -15 → exit 4).
- The branch's `src`, `docs` and `tests` apply to tag 2.9.0 (offsets only); 151 tests pass there.
  The `ROADMAP.md` hunk conflicts against 2.9.0 (bookkeeping only).

## Requirement → evidence matrix

| R | Status | Evidence |
|---|---|---|
| R1 | ✅ | `TestAutoScalerSignal`; no launch after "Autoscale stop" in the F1 runs |
| R2 | ✅ | `TestPublisherSignal`; same version, entries and checks; no check after stop with a busy relay |
| R3 | ⚠️ F1 | connected clients drain ≤ 10 s, rows disconnected not evicted (USR1 and USR2) |
| R4 | ❌ F1 | met when no client ever connected; fails once one has and a launched client is still starting |
| R5 | ⚠️ F1 | drained clients exit 0; the late client exits 5 |
| R6 | ✅ | idle relay retires and exits 0; busy relay drains, all tasks done, rows disconnected |
| R7 | ⚠️ F1, F2 | the bound is stated under `versionchanged:: 2.9.1` but understates two cases |
| R8 | ✅ | 29 tests in `tests/test_autoscale_drain.py` |

Unmapped changes: none beyond the seed/ROADMAP status flips.

## Findings

### [HIGH/CONFIRMED] F1 — a client launched before the signal but not yet registered is abandoned
- **Where:** `src/hypershell/cluster/remote.py:1118-1137` (`never_connected` keys on the heart
  monitor's `startup_phase`); `server.py:1045` (unchanged) ends the heart monitor once no client
  beats and scheduling is over.
- **Failure scenario:** once any client has ever connected, a client launched before the signal and
  still starting finds the server gone: the cluster waits 5 s, warns "left running", exits 0, and the
  late client exits 5 on ConnectionRefused (its batch job would read FAILED).
- **Evidence:** `probe.py --args "-I 1 -X 1 -Y 1 -P 1 -T 2" --delay-from 2 --delay 10` → main exit 0
  after 10.5 s, second client exit 5, `ConnectionRefusedError`, "still running after 5 seconds - left
  running". Same with one busy client and a second still starting (`-X 2 -Y 2`).
- **Touches:** R4, R5, R7 (start-up term).

### [MEDIUM/CONFIRMED] F2 — the stated bound is too low when a client holds more tasks than threads
- **Where:** `docs/_include/signals.rst:17`; the wording comes from GOAL R7.
- **Failure scenario:** held and staged tasks run one after another on the client's threads, so the
  drain is their sum, not the longest one; a caller sizing its grace period from the text sends
  SIGTERM too early.
- **Evidence:** `-b 5 -N 1`, five `sleep 4` → exit 0 after 17.9 s against a stated ~14 s; busy relay
  with three `sleep 6` → 19.4 s.
- **Touches:** R7.

Not graded: a pre-existing hang when stdin is still open (the server waits on its submitter), on
develop and the branch alike, outside C2's scope; a WARNING "Stopping (autoscaler)" during a normal
drain when the server ends first.

## Human-gate triggers

- **Triggered:** F1 is CONFIRMED in `cluster/remote.py` (high-blast-radius core).

## Review cycle 2 — changes-requested (2026-11-30)

- **Reviewed commit:** 845b1f51  ·  **Mode:** fresh blind pass over the full spec-excluded diff,
  graded against GOAL.md as amended in 0323f64f (maintainer's heart-monitor hold; R7 per client).

### Verification run

- `tests/test_autoscale_drain.py` → 42 passed; autoscale, cluster, topology, signal, heart-monitor
  suites and `tests/cluster` → 653 passed, 1 skipped; `test_topology_plan.py` → 116 passed; relay,
  cluster, server and compare suites → 758 passed.
- `sphinx -W --keep-going -b html docs` → exit 0.
- CLI probes in throwaway sites: zone discovery, busy bundled client, busy relay under
  `hs server --autoscaling`, no-client with staged tasks, failed-then-good launch, launcher that
  outlives its client, unpatched 2.9.0 relay against the patched server.
- The `src`, `docs` and `tests` diff applies to tag 2.9.0 (offsets only); the drain tests give 42
  passed there.

### Requirement → evidence matrix

| R | Status | Evidence |
|---|---|---|
| R1 | ✅ | drain tests; zone-discovery run: no launch after "Autoscale stop", exit 0 in 9.3 s |
| R2 | ⚠️ F2 | same version, entries and checks after the signal, except the check-to-publish race |
| R3 | ⚠️ F1 | busy bundled client exit 0 in 8.7 s; busy relay exit 0 in 7.8 s |
| R4 | ✅ | no client + staged → exit 0 in 2.1 s, 3 reverted; failed-then-good → 3.4 s; late-client tests |
| R5 | ✅ | all held and staged tasks exit 0; rows disconnected, not evicted |
| R6 | ✅ | idle relay retires; busy relay drains; unpatched 2.9.0 relay exits 0 |
| R7 | ✅ | per-client bound in `signals.rst` under `versionchanged:: 2.9.1` |
| R8 | ✅ | 42 tests; every test marked unit or integration |
| C1–C4, hold, R7 per client | ✅ (C3 ⚠️ F1) | `wait_exits`; `HeartMonitor.hold` defaults to None (`TestHeartMonitorHold`); no CLI change |

Unmapped changes: none.

### Findings

#### [MEDIUM/CONFIRMED] F1 — after a failed launch, the hold outlives every registration
- **Where:** `src/hypershell/cluster/remote.py` `holds_server` (`return ever < actuator.started`).
- **Failure scenario:** a launch that exits without registering leaves `ever < started` true for the
  rest of the run. After the signal, with every client gone, the server is then held for as long as
  any launched process runs, even one whose client registered and left (a launcher that outlives its
  client, a hung process). C3's 5-second wait and its "left running" warning never come into play.
- **Evidence:** `hs cluster --autoscaling fixed -P 1 -I 1 -X 1 -Y 1 --launcher "sh wrap.sh"` with a
  wrapper that sleeps 25 s after its client exits: without a failed launch, exit 0 in 8.1 s with
  "still running after 5 seconds - left running"; with launch 1 exiting 7 first, exit 0 in 27.4 s
  and no warning. A unit probe (launch 1 exited 7, launch 2 running and registered, SIGUSR1 set)
  gives `holds_server() = True`.
- **Touches:** R3, C3, the maintainer's hold clarification.

#### [LOW/CONFIRMED] F2 — a check that sees the signal late can still publish
- **Where:** `src/hypershell/cluster/topology.py` `TopologyPublisher.publish`.
- **Failure scenario:** the signal lands while `check()` reads the zone loads, after its own signal
  check; a changed plan is then published with new targets after the signal, and a relay may launch
  site clients that are told to shut down at once.
- **Evidence:** forced interleaving (`RECEIVED` set inside a patched `read_zone_loads`, a new relay
  with `init=2`), fixed and dynamic policies: `check 2 (signal during read) -> PUBLISH`, then a new
  version with `r2-default` target 2.
- **Touches:** R2.

#### [LOW/CONFIRMED, pre-existing] F3 — SIGUSR1 does not drain while stdin is still open
- **Where:** `ServerThread.run_with_exceptions` blocks in `wait_submitter()`.
- **Evidence:** autoscaling and local `hs cluster` with stdin from an open fifo: still running after
  30 s and 20 s. Same on develop and on 2.9.0; outside C2's scope. Not graded; candidate seed.

### Human-gate triggers

- **Triggered:** F1 is CONFIRMED in `cluster/remote.py` (high-blast-radius core). This is cycle 2 of
  ≤3; a remediation would be reviewed in the last cycle.

## Review cycle 3 — changes-requested (2026-11-30)

- **Reviewed commit:** 8ae8ce0f  ·  **Mode:** fresh blind pass over the full spec-excluded diff,
  graded against GOAL.md as amended in 195279d2 (the hold discounts failed exits).

### Verification run

- `tests/test_autoscale_drain.py` → 52 passed; 15 related files (autoscale, cluster, topology,
  server state machine, zone) → 658 passed, 1 skipped; 7 relay and signal files → 221 passed.
- `sphinx-build -W --keep-going -q -E -b html docs` → exit 0.
- CLI probes in throwaway sites, with the signal sent after 65 s of idle (S1–S8 below), and a
  2 s-poll control.
- The `src`, `docs` and `tests` diff applies to tag 2.9.0; the drain tests give 52 passed there.

### Requirement → evidence matrix

| R | Status | Evidence |
|---|---|---|
| R1 | ✅ | `TestAutoScalerSignal`; no launch after the signal in S2–S4 |
| R2 | ✅ | `TestPublisherSignal`, the late-signal publish test; no new version after the signal (S1, S5) |
| R3 | ⚠️ F1 | cluster ✅ (S3 client left, exit right after); server after idle ❌ (S5-idle, 26.0 s) |
| R4 | ⚠️ F1 | never-connected ✅ (S8, 1.2 s); late launch ✅; connected-then-left after idle ❌ (S4 24.6 s, S5-left 24.3 s) |
| R5 | ✅ | rows disconnected, not evicted (S3); SIGUSR1 and SIGUSR2 tests |
| R6 | ✅ | idle relay retired and exits 0 (S5-idle); busy relay finishes and exits 0 (S1) |
| R7 | ⚠️ F1 | bound documented; actual drain exceeds it after idle (S2 21.2 s, S3 26.7 s) |
| R8 | ⚠️ | 52 tests; none signals after an idle longer than the poll |
| C1–C4, hold, failed-exit discount | ✅ | `TestHeartMonitorHold`, `TestClusterHoldsServer`, the lingering-launch and failed-launch tests |

Unmapped changes: none.

### Findings

#### [HIGH/CONFIRMED] F1 — after an idle period the drain waits out the scheduler's back-off
- **Where:** `src/hypershell/cluster/remote.py` `AutoScalingCluster.run_with_exceptions`,
  `src/hypershell/cluster/topology.py` `AutoScalingServer.run_with_exceptions`; the cause is
  `server.py` `Scheduler.load_bundle`/`back_off` (unchanged): the signal is read only between waits,
  and an idle back-off doubles up to `server.poll` (30 s by default). The bound in
  `docs/_include/signals.rst` has no term for it.
- **Failure scenario:** clients are told to shut down, and the heart monitor ends, only once the
  scheduler reads the signal. A cluster or server idle for longer than the poll at the signal (the
  downstream case: the end of a pipeline) exits up to `server.poll` later than R3, R4 and R7 allow.
  Every drain still ends with exit 0 and correct rows.
- **Evidence:** S4 `hs cluster --autoscaling dynamic … -X 0`, idle 65 s → exit 0 after 24.6 s;
  scheduler logged `Signal interrupt (SIGUSR1)` 23.3 s after the signal. S5-left / S5-idle
  `hs server --autoscaling` with a relay → 24.3 s / 26.0 s. S3 one idle client → 26.7 s; the same
  with `-Q 2` → 0.6 s. S2 task finished 0.65 s before the signal → 21.2 s. S8 no client ever →
  1.2 s (unaffected). `Scheduler.wake()` already exists to end a back-off at once.
- **Touches:** R3, R4, R7, R8.

### Not graded (pre-existing)

- The same back-off delay on non-autoscaling clusters: `hs cluster --forever -N 1`, idle 65 s,
  SIGUSR1 → 26.8 s. Outside this GOAL.
- A SIGHUP after SIGUSR1 overwrites the received signal (`core/signal.py` `handler`; log rotation then
  resets it), against invariants §8. `handler(SIGUSR1); handler(SIGHUP)` leaves `check_signal()` at 1.
  No end-to-end effect reproduced.

### Human-gate triggers

- **Triggered:** F1 is CONFIRMED in `cluster/remote.py` (high-blast-radius core), at cycle 3 of ≤3:
  the review loop has not converged, so the next step is the maintainer's.

## Review cycle 4 — changes-requested (2026-11-30)

- **Reviewed commit:** a0fb38f7  ·  **Mode:** fresh blind pass over the full spec-excluded diff,
  graded against GOAL.md as amended in c6730628 (wake the scheduler on the signal). A fourth cycle,
  authorized by the maintainer at cycle 3.

### Verification run

- `tests/test_autoscale_drain.py` → 65 passed (and 65 on 2.9.0 with the patch applied); 24 related
  files plus `tests/cluster` → 988 passed, 1 skipped.
- `sphinx-build -W --keep-going -q -E -b html docs` → exit 0.
- CLI probes at the default 30 s poll after 40 s idle (cluster with an idle client 1.3 s, client
  left 1.4 s, no client 2.1 s, server with idle site client 3.0 s); busy, delayed, failing and
  lingering launchers; SIGUSR1 and SIGUSR2; two sites; a two-zone relay; an evicted client.

### Requirement → evidence matrix

| R | Status | Evidence |
|---|---|---|
| R1 | ✅ | no launch after "Autoscale stop" in any probe |
| R2 | ✅ | 0 `Topology … published` after the stop across 5 server logs |
| R3 | ✅ | 1.3–3.0 s after 40 s idle; lingering launcher 5.7 s (C3) |
| R4 | ✅ | no client 2.1 s; failing launcher 2.1 s with staged tasks reverted; delayed launch waited for |
| R5 | ✅ | rows disconnected, not evicted; client exit 0 |
| R6 | ⚠️ F1 | idle relay retired (11.5 s), busy relay drains (20.1 s), two sites and two zones exit 0 |
| R7 | ⚠️ F2 | bounds hold (18.6 s, 25.1 s, 11.5 s); the docs name a key that does not exist |
| R8 | ✅ | 65 tests, all tagged |
| C1–C4, hold, failed-exit discount, scheduler wake | ✅ | as above |

Unmapped changes: none.

### Findings

#### [MEDIUM/CONFIRMED] F1 — a relay whose site client is still starting is retired as idle
- **Where:** `src/hypershell/cluster/topology.py` `idle_identities` and `TopologyPublisher.drain`.
- **Failure scenario:** a relay reports its site clients on its heartbeat, and launches right after
  the topology read that follows a beat, so a launch from zero is seen by the server only on the next
  beat, up to one `relay.upstream.heartrate` (10 s) later. A signal inside that window names the
  relay retired; the relay stops its site server and SIGTERMs the site client it launched before the
  signal, and the staged task is reverted, not run. The cluster side waits for such a client (the
  hold); the relay side kills it.
- **Evidence:** `hs server --autoscaling -P 2`, `hs relay -N 1 --launcher 'sh wrap.sh'` (wrapper sleeps
  20 s, then execs the client), `hs submit sleep 2`, SIGUSR1 3 s after `Autoscale adding client`:
  server exit 0 in 10.1 s, `retired … (no site client while the server drains)`, `Reverted 1 staged
  tasks never delivered`, `completed: 0 incomplete: 1`; relay `Terminating site client`, the wrapper
  never exits. Control, signalled 14 s after the launch: not retired, task completes, wrapper rc 0.
- **Touches:** R6.

#### [LOW/CONFIRMED] F2 — the drain bound names `relay.heartrate`, which is not a key
- **Where:** `docs/_include/signals.rst:25` (and GOAL R7's shorthand).
- **Evidence:** `hs config get relay.heartrate` → exit 3, not found; `hs config get
  relay.upstream.heartrate` → `10`.
- **Touches:** R7.

### Human-gate triggers

- Not triggered by file (`topology.py` and docs are outside the core list), but the loop has run past
  its bound (cycle 4 of the maintainer's authorized 4): the next step is the maintainer's.

## Review cycle 5 — changes-requested (2026-12-01)

- **Reviewed commit:** 797a27ea  ·  **Mode:** fresh blind pass over the full spec-excluded diff,
  graded against GOAL.md as amended in 3c7f0cbf (retire an idle relay only on a beat after the
  signal) and 797a27ea (two `relay.upstream.heartrate` periods for an idle relay). A fifth cycle,
  authorized by the maintainer at cycle 4.

### Verification run

- `tests/test_autoscale_drain.py` → 72 passed (and 72 on 2.9.0 with the patch applied); 23 related
  files → 1002 passed, 1 skipped; server, cluster, dispatch, stream, relay and zone files → 329 passed.
- `sphinx-build -W --keep-going -q -E -b html docs` → exit 0.
- `git apply --check` of the src/docs/tests diff on `git archive 2.9.0` → clean.
- CLI probes: busy cluster client after 40 s idle (10.6 s, task end + 0.6 s); lingering launcher
  (5.4 s, warned, left running); idle relay after 40 s idle (21.6 s); site client still starting at
  the signal (25 s wrapper: 28.4 s, not retired, exit 0); two clients, one starting beside one
  holding 3 × 30 s (89.6 s, per-client sum).

### Requirement → evidence matrix

| R | Status | Evidence |
|---|---|---|
| R1 | ✅ | launches stop at `Autoscale stop` in every probe |
| R2 | ✅ | no version published after the signal |
| R3 | ✅ | 10.6 s busy, 5.4 s lingering launcher, 31.9 s busy site client |
| R4 | ✅ | no client ever, client left before the signal, both signals |
| R5 | ✅ | rows disconnected, not evicted; client exit 0 |
| R6 | ⚠️ F1 | idle relay retired in 21.6 s; a relay still starting its client is not retired |
| R7 | ✅ | every probe within the documented bound, two periods for an idle relay |
| R8 | ✅ | 72 tests, all tagged |
| C1–C4, hold, failed-exit discount, scheduler wake, post-signal beat | ✅ | as above |

Unmapped changes: none. Invariants §5, §8, §10, §11, §12: clean.

### Findings

#### [MEDIUM/CONFIRMED] F1 — a relay that launches from a version it read after its first post-signal beat is retired and kills that client
- **Where:** `src/hypershell/cluster/topology.py:226` `idle_identities`, used by `drain()` at `:524`,
  `drained_after` at `:455`; the relay fetches after each beat (`relay/upstream.py:1062`).
- **Failure scenario:** a version raising an idle relay's target from 0 is published just before the
  signal, and the relay has not read it. Its first beat after the signal reports 0 clients; the fetch
  that follows reads the old version and launches a site client. The drain has counted that beat and
  names the relay retired; on its next beat the relay ends and `reap_site_clients` SIGTERMs the client
  while it is still starting. The killed client held no task, and the bound holds.
- **Evidence:** `hs server --autoscaling -P 2`, `hs relay -N 1 --launcher 'sh wrapper.sh'` (30 s
  delay), `hs submit sleep 1`, SIGUSR1 at once on `target: 1`: server `retired … (no site client while
  the server drains)`; relay `launching 1`, `Autoscale adding client`, `Terminating site client`,
  `Ended 1 site clients still running after the site finished`; wrapper `start` 8 s after the signal,
  then `TERM`. Server exit 0 in 21.2 s. Reproduced at heartrate 20 (60 s delay) and on 2.9.0 with the
  patch applied.
- **Touches:** R6.

### Not graded (pre-existing)

- A relay with site clients can likewise launch one after the signal from an unread version; the
  relay's own end-of-run SIGTERM ends it if still starting (not reproduced).
- A launcher that returns before its client starts is invisible to the hold (follows from the
  accepted design).

### Human-gate triggers

- Not triggered by file (`topology.py` is outside the core list), but the loop has run its fifth and
  last authorized cycle: the next step is the maintainer's.

### Maintainer disposition (2026-12-01)

F1 accepted as a known gap and recorded in GOAL.md's Clarifications; relay-side drain awareness is
seeded for 2.10. No code change after 797a27ea: verdict approved at that commit.
