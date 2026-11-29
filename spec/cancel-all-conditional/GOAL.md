# GOAL — `Task.cancel_all` leaves a completed task as it is

> **Origin spec.** The *what* and *why* — the locked contract `hs-review` grades against.
> The *how* lives in [`PLAN.md`](PLAN.md) and [`TECH.md`](TECH.md) (written by `hs-plan`).
> Keep this at the right altitude: solved and bounded, but not over-specified — leave design
> freedom for the plan. Edit requirements here; do **not** silently drift them during build.

- **slug:** cancel-all-conditional
- **kind:** fix
- **appetite:** small
- **target:** 2.9.1  ·  *seed `target: 2.9.x`; the maintainer set it for 2.9.1, built right after
  2.10.0a1 (2026-11-29) and cherry-picked onto `master`. The fix must apply cleanly to tag `2.9.0`
  as well as to `develop`.*
- **GOAL sign-off:** delegated to the foreman for this series (maintainer's ruling). The questions
  in **Clarifications** are the foreman's to answer before `/hs-build`.

## Problem

`Task.cancel_all` writes each row by `id` "whatever state it is in" (`data/model.py:1746-1764`):
`schedule_time` and `completion_time` to now, `exit_status` to `CANCEL_STATUS`. A caller that
cancels its unfinished tasks has to read which are unfinished first, then cancel those ids. A result
that lands between the read and the write is overwritten: a task that succeeded or failed reads as
cancelled, its real exit status is lost, and its completion time is restamped. **Pre-existing**;
`data/model.py` is unchanged since `2.9.0`.

Reproduced while shaping, on `develop` `5ce43299` (SQLite, throwaway site): a task completed with
exit status 0, then `Task.cancel_all([its id, …])`. Afterwards the row read `exit_status -1` with a
new `completion_time`, and the call returned its id among those cancelled. A task already cancelled
was cancelled again, its `completion_time` restamped.

The other order is already safe: a result that arrives after a cancel is classified STALE, because
the cancel restamps `schedule_time` and the result write matches on the dispatch. `hs update
--cancel` is safe too: its filter is part of the UPDATE itself. Only the model's by-id cancel is
unconditional.

External submitters use exactly the read-then-cancel pattern, and each now carries its own
conditional copy of the cancel to avoid this: `hypershell-mcp` (`backend.py`,
`cancel_unfinished`) and `nf-hypershell`'s bridge (`bridge.py`, `cancel_all`). Nothing in
HyperShell's own source calls `cancel_all` except `Task.cancel`.

**Downstream requirements** (`hypershell/hypershell-nextflow`, `DESIGN.md` *What HyperShell should
grow*, item 7, posted 2026-11-29): a conditional cancel in `hypershell.data`, called by ids, that
skips rows already completed (guarded like `completion_time IS NULL`); a way to tell which ids it
actually cancelled, as a return value or a count; and a signature stated here, because the plugin
imports it directly. It is a prerequisite for `submitter-lease` (2.10.0); `hypershell-mcp` has the
same race. The plugin's Part II (`upstream-conditional-cancel`) waits on a release carrying this.

## Outcome / vision

Cancelling a task that has already completed is a no-op, decided in the same statement as the
write, so no caller needs its own copy of the cancel, and the caller learns which of its ids were
cancelled.

## Acceptance criteria (the contract)

**The signature** (C1), unchanged from 2.9.0, on the model the plugin already imports:

```python
# hypershell.data.model.Task
@classmethod
def cancel_all(cls, ids: List[str]) -> List[str]: ...   # the ids cancelled, in the order given
@classmethod
def cancel(cls, id: str) -> bool: ...                   # True only if that task was cancelled
```

- **R1** — WHEN `Task.cancel_all` is given the id of a task whose `completion_time` is set
  (succeeded, failed, or already cancelled), it SHALL leave that row unchanged and SHALL leave its id
  out of the ids it returns.
- **R2** — WHEN `Task.cancel_all` is given the id of a task with no `completion_time` (unscheduled,
  or scheduled and not complete), it SHALL cancel it as today (`schedule_time` and
  `completion_time` now, `exit_status` `CANCEL_STATUS`) and SHALL include its id in the ids it
  returns.
- **R3** — The completion check SHALL be part of each row's write, not a separate read, so a result
  committed after the caller's read and before or during the cancel survives, including a result
  whose write the cancel waited on.
- **R4** — The existing contract SHALL hold: one transaction for the call; a row that is gone raises
  `StaleDataError` and nothing of the call is committed; a row missed under contention is re-run
  only while it is still not complete, at most `CONTENDED_RERUNS` times, and at the bound is logged
  as a warning, left as it is and left out of the ids returned.
- **R5** — The ids returned SHALL be exactly those cancelled by this call, in the order given, so
  `len()` of the result is the count. `Task.cancel(id)` SHALL return true only when that task was
  cancelled. The docstrings SHALL say which ids are left out and why (complete before or during the
  call; contended at the bound), and how a caller tells the two apart (C2).
- **R6** — Tests SHALL: complete a task and then cancel it by id, and assert its result survives
  and its id is not returned; cancel a mix of complete, already cancelled and unfinished ids and
  assert the return and every row; and, on PostgreSQL, land a result while the cancel waits on its
  row lock and assert the result survives.
- **R7** — The repository's statement of the write paths (`AGENTS.md` and
  `.agents/factory/invariants.md` §1) SHALL list `Task.cancel_all` among the writes conditional on
  `completion_time IS NULL`, still strict on a gone row.

## Non-goals (no-gos)

- **No command-line change.** `hs update --cancel` already conditions in its UPDATE and is not
  touched; the CLI ruling of 2026-11-29 is not engaged.
- **No unconditional "cancel even if complete"** form is kept or added (C1).
- **No set-based or chunked cancel.** The call stays one UPDATE per row in one transaction; a caller
  that cancels many ids chooses its own chunks. Statement cost is `server-per-task-statement-overhead`.
- **No cancel that reaches a running process** (`evicted-client-fencing-and-cancel-reach`).
- **No change to the downstream bridges** (`hypershell-mcp`, `nf-hypershell`); each adopts the fix
  in its own repository.

## Clarifications

Proposed in shaping on 2026-11-29 by the shaping agent, which could not ask the maintainer. GOAL
sign-off is delegated to the foreman for this series. **C1 to C3 are open: questions the foreman must
answer before `/hs-build`.** `/hs-plan` designs to the proposal in each.

- **C0 — Kind, appetite, target** (seed, `status: unshaped`): `fix`, appetite `small`, target
  2.9.1 (maintainer, 2026-11-29). The seed's R1 to R4 carried forward as R1, R3, R4 and R6; R2, R5
  and R7 added for the downstream signature requirement and the repository's own statement of the
  write paths.
- **C1 — Ruled (foreman, 2026-11-29): change `cancel_all` in place, or add a new name?** *Proposed: in place*,
  keeping the 2.9.0 signature: no caller is known to want a completed row overwritten (the seed's
  question; both external callers carry conditional copies to avoid it), and one cancel is simpler
  than two. The cost: a caller cannot feature-detect the fix; it must require HyperShell 2.9.1 or
  later (the plugin already checks a version range at start). The alternative, a new classmethod
  (for example `Task.cancel_unfinished(ids) -> List[str]`) beside an unchanged `cancel_all`, can be
  detected with `hasattr`, but keeps the overwrite available and doubles the surface; its name
  would be fixed in this GOAL before build. **Ruling: in place**, keeping the 2.9.0 signature; the
  release notes and docstring say callers require 2.9.1 or later.
- **C2 — Ruled (foreman, 2026-11-29): must the return tell "already complete" from "contended at the bound"?**
  *Proposed: no*; the return stays the list of ids cancelled (R5), and the docstring says how to tell
  the rest apart: a row left out that reads complete was complete; one that still reads unfinished
  was contended at the bound (a WARNING names it), and a caller may cancel it again. A richer return
  would change the signature the plugin imports. **Ruling: no, as proposed.**
- **C3 — Ruled (foreman, 2026-11-29): is it acceptable that cancelling an already-cancelled task becomes a
  no-op** (its `completion_time` no longer restamped, its id no longer returned)? *Proposed: yes*;
  it follows from R1, and a cancelled task is complete. **Ruling: yes, as proposed.**

## Related materials

- Seed: `issues/cancel-all-conditional.md`
- Downstream: `hypershell/hypershell-nextflow` `DESIGN.md`, *What HyperShell should grow*, item 7
  (2026-11-21; requirements posted 2026-11-29); its seed `upstream-conditional-cancel`.
- Prerequisite of: `issues/submitter-lease.md` (2.10.0). Related:
  `issues/evicted-client-fencing-and-cancel-reach.md`.
- Source: `src/hypershell/data/model.py` (`Task.cancel_all`, `Task.cancel`, `Task.__write_rows`,
  `Task.revert_staged`), `tests/test_contended_recovery.py`, `tests/test_contended_write.py`.
