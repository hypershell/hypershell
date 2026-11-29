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
