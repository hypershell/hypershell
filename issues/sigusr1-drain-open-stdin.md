---
status: unshaped
kind: fix
appetite: small
target: 2.9.x
lane: public
---

# SIGUSR1 does not drain a cluster while its task input is still open, and is slow after an idle period

> **Candidate, not a contract.** `/hs-feature` promotes this into `spec/{slug}/GOAL.md`, where
> appetite, non-goals and R-IDs get negotiated. Do not copy it verbatim.

## Problem

`hs cluster` reads its tasks from stdin by default. While that input stays open, SIGUSR1 stops
scheduling but the run never drains: the server thread blocks in `wait_submitter()`
(`ServerThread.run_with_exceptions`, `server.py`), so its clients are never told to shut down and
the process stays up until it is terminated.

Evidence: `autoscaling-cluster-ignores-usr1` review cycles 1 and 2 (2026-11-29, 2026-11-30). An
autoscaling `hs cluster` with stdin from a fifo held open was still running 30 s after SIGUSR1; its
log shows `Done (autoscaler)` and `Done (scheduler)`, and the client row is not disconnected. A local
`hs cluster -N 1` in the same setup was still running after 20 s. The same holds on `develop` and
on 2.9.0.

A second, related delay: on a non-autoscaling cluster, SIGUSR1 is read only between the scheduler's
back-off waits (`Scheduler.load_bundle`/`back_off`, `server.py`), which grow to `server.poll` (30 s
by default) while idle. `hs cluster --forever -N 1`, idle for 65 s, exited 26.8 s after SIGUSR1
(`autoscaling-cluster-ignores-usr1` review cycle 3, 2026-11-30). That cycle wakes the scheduler for
the autoscaling cluster and server only (`Scheduler.wake()`); the other cluster kinds still wait.

## Why it was deferred

Pre-existing and outside `autoscaling-cluster-ignores-usr1`, whose outcome is parity with the other
clusters, which all behave this way. The downstream Nextflow launcher starts the cluster with stdin
from `/dev/null`, so it is not affected.

## Outcome / vision

SIGUSR1 drains a run whether or not its task input is still open: no new task is read or
scheduled, connected clients finish what they hold, and the process exits 0. The signal is read at
once, not at the end of an idle back-off.

## Sketch of the acceptance criteria

- **R1** — WHEN SIGUSR1 reaches `hs cluster` (local, remote, ssh, autoscaling) or `hs server` while
  its task input is still open, the run SHALL stop reading input, drain its clients as it does with
  input closed, and exit 0 within the documented drain bound.
- **R2** — Tasks already read and committed SHALL be kept; lines not yet read are left unread.
- **R3** — WHEN SIGUSR1 reaches any cluster kind after an idle period longer than `server.poll`,
  the drain SHALL begin within a second or two, not at the end of the back-off.
- **R4** — A run whose input closes normally SHALL behave as today.

## Notes

- Decide what happens to a line the submitter has read but not yet committed.
- Check `hsx`, which reads a file, the same way.
- Related: `spec/autoscaling-cluster-ignores-usr1/REVIEW.md` (cycle 2, F3); `docs/_include/signals.rst`.
- Found by: `autoscaling-cluster-ignores-usr1` review (2026-11-29).
