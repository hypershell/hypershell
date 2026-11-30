---
status: unshaped
kind: fix
appetite: small
target: 2.9.x
lane: public
---

# A SIGHUP after SIGUSR1 or SIGUSR2 erases the drain request

> **Candidate, not a contract.** `/hs-feature` promotes this into `spec/{slug}/GOAL.md`, where
> appetite, non-goals and R-IDs get negotiated. Do not copy it verbatim.

## Problem

`core/signal.py` `handler` stores every signal it catches in the one global `RECEIVED`, so a SIGHUP
that arrives after SIGUSR1 or SIGUSR2 replaces it. The file-log handler then sees SIGHUP, rotates the
log and calls `reset_signal()` (`core/logging.py`, `RotatingFileHandler.emit`), which leaves no
signal at all. This contradicts `invariants.md` §8: "USR1/USR2 are never reset".

Evidence: `autoscaling-cluster-ignores-usr1` review cycle 3 (2026-11-30): in process,
`handler(SIGUSR1); handler(SIGHUP)` leaves `check_signal()` at `SIGHUP` (1). No end-to-end effect was
reproduced. Code that reads the raw flag after a drain began (the scheduler's `load_bundle`, the
autoscaling cluster's hold, `AutoScalingServer.never_connected`) would stop seeing the drain; the
autoscaler and topology publisher keep their own flag and are not affected.

## Why it was deferred

Pre-existing and outside `autoscaling-cluster-ignores-usr1`, which does not change `core/signal.py`.
It needs a choice of how SIGHUP and a drain signal coexist.

## Outcome / vision

A drain request, once received, stays in force for the life of the process; a later SIGHUP still
rotates the log.

## Sketch of the acceptance criteria

- **R1** — WHEN SIGHUP arrives after SIGUSR1 or SIGUSR2, `check_signal()` SHALL still report the drain
  signal, and the log SHALL still rotate.
- **R2** — SIGUSR2 after SIGUSR1 SHALL behave as today.
- **R3** — A test SHALL drive SIGUSR1, then SIGHUP, through a running cluster with file logging, and
  show the drain completes.

## Notes

- One shape: keep the drain signal and a pending-rotation flag apart, so the log handler resets only
  its own flag.
- Related: `spec/autoscaling-cluster-ignores-usr1/REVIEW.md` (cycle 3, not graded); `invariants.md` §8.
- Found by: `autoscaling-cluster-ignores-usr1` review (2026-11-30).
