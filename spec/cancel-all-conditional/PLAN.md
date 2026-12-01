# PLAN — `Task.cancel_all` leaves a completed task as it is

> **Status:** Draft for review · **Last updated:** 2026-11-29
> **Authoritative technical design.** The *how*. Vision/contract is [`GOAL.md`](GOAL.md);
> the phased executable roadmap is [`TECH.md`](TECH.md). Backing detail is in
> [`research/`](research/). Every design element traces to a GOAL R-ID.

## 1. Summary

`Task.cancel_all` becomes a write conditional on `completion_time IS NULL`, using the conditional
form its own helper already has (`__write_rows(pending=True, strict=True)`, the form `confirm_all`
uses): the check is in each row's UPDATE, a gone row still raises, a contended row is re-run only
while it is still pending. The signature and return are unchanged from 2.9.0, so the fix
cherry-picks onto `master` as is (`data/model.py` has not changed since `2.9.0`). One line of
behaviour, two docstrings, the repository's statement of the write paths, and tests.

## 2. Design

### 2.1 The write — `src/hypershell/data/model.py`

`Task.cancel_all(ids)`: the same `values` (`schedule_time`, `completion_time` now;
`exit_status` `CANCEL_STATUS`), path `'cancel'`, consequence `'task not cancelled'`, prefix `'c_'`,
now with `pending=True, strict=True`. What that gives, per row (research 01):

| Row at the write | Outcome | Returned | Log |
|---|---|---|---|
| no `completion_time` | cancelled | yes | TRACE `Cancelled task` |
| `completion_time` set (succeeded, failed, cancelled), before or during the call | unchanged | no | DEBUG `Ignored cancel … already complete` |
| missed under contention, still pending | re-run ≤ `CONTENDED_RERUNS`; at the bound unchanged | only if it landed | DEBUG per re-run; WARNING at the bound |
| gone | `StaleDataError`; whole call rolled back | — | — |

The ids come back in the order given. One transaction, one commit. The statements are cached per
column set, condition and prefix, so the cost of a first-attempt match stays one UPDATE per row;
a completed row adds one SELECT. A duplicate id in `ids` is cancelled once and returned once (the
second write finds it complete); before, it was written and returned twice.

`Task.cancel(id)` is unchanged code: `cancel_all([id]) == [id]`, now false for a completed task.

### 2.2 The docstrings (R5, C2)

`cancel_all`: one transaction; each row one UPDATE by `id` that matches only while the row has no
`completion_time`; returns the ids cancelled by this call, in the order given (its length is the
count); an id left out was either complete before or during the call (a row that now reads
complete) or missed under contention at the bound (a row that still reads unfinished; a WARNING
names it; cancelling it again is safe); a gone row raises `StaleDataError` and nothing is
committed. `cancel`: true only when that task was cancelled by this call.

### 2.3 The repository's statement of the write paths (R7)

`AGENTS.md` (the contended-write passage, about lines 655-680) and `.agents/factory/invariants.md`
§1 (lines 24-64): `Task.cancel_all` is described as "by id, conditional on `completion_time IS
NULL` (a row completed, failed or already cancelled, before or during the call, is skipped and left
out of the ids returned); returns the ids cancelled, leaving out a row not cancelled at the bound",
and stays in the list of writes that raise `StaleDataError` on a gone row. The two files are kept in
lockstep, as `invariants.md` requires.

### 2.4 Docs

No prose page documents `Task.cancel_all` (the Python API pages cover client, server, submit and
cluster), so no `.. versionchanged::` marker applies. The user-facing note goes in the squash commit
body that `hs-publish` drafts: "`Task.cancel_all` (and `Task.cancel`) no longer overwrite a task
that has completed; the ids returned are those cancelled."

### Requirement → design map

| R-ID | Design element(s) that satisfy it |
|------|-----------------------------------|
| R1   | 2.1: `pending=True` — the UPDATE matches only `completion_time IS NULL`; a complete row is skipped and not returned |
| R2   | 2.1: an unfinished row is written as before and returned |
| R3   | 2.1: the condition is in the UPDATE's WHERE; a row completed while the cancel waited is read as complete and skipped |
| R4   | 2.1: `strict=True` keeps the gone-row raise; the re-run only while still pending; one transaction |
| R5   | 2.1 (order, `cancel`) and 2.2 (docstrings) |
| R6   | §6 tests |
| R7   | 2.3 |

## 3. Invariant gate (AGENTS.md constitution check)

Gate 1 (before research): §1 (task lifecycle, contended writes), §2 (`CANCEL_STATUS`), §6 (a staged
revert never touches a cancelled row), §12. Nothing in the GOAL is at odds with them. Gate 2:

- **§1 Task lifecycle** — state stays a function of the nullable columns; "cancelled" is still
  `exit_status == CANCEL_STATUS` with `completion_time` set. The write stays a per-row UPDATE by id
  with its own count, re-run only while a fresh read says the row still qualifies
  (`completion_time IS NULL`), at most `CONTENDED_RERUNS`, with a WARNING and a safe outcome at the
  bound — the TimescaleDB 0-row rule is honoured by the same helper as `revert_staged` and
  `confirm_all`. No `bulk_update_mappings`, no ORM flush. Transition logic stays a `Task`
  classmethod.
- **§2 `exit_status`** — `CANCEL_STATUS` (`-1`) unchanged; no new sentinel.
- **§6 Shutdown** — staged reverts already skip a cancelled row; unaffected.
- **§10 Command line** — no change; `hs update --cancel` is a different path, untouched.
- **§12 Conventions** — tests tagged `@mark.unit` (SQLite) and run in the PostgreSQL-only module
  under its existing skip; no docs prose page applies (2.4).

### Deviation justifications

| Deviation | Why needed | Simpler alternative rejected because |
|-----------|-----------|--------------------------------------|
| — | — | — |

## 4. Rabbit holes (resolved)

- *Does the conditional form need new statements?* No: `__row_statements(condition='pending')` and
  `__write_rows(pending=True, strict=True)` already exist and are exercised by `confirm_all`
  ([`research/01`](research/01-cancel-write-path.md)).
- *Does anything rely on overwriting a completed row?* No caller in `src/` or the tests; both
  external callers carry their own conditional copies ([`research/01`](research/01-cancel-write-path.md)).
- *Can the race be tested without PostgreSQL?* Yes, with the driver-level loss and a change made
  meanwhile (`DriverContention.lose(…, meanwhile=…)`).
- *Cherry-pick onto 2.9.0?* `data/model.py` and both test modules are identical in `2.9.0`; the
  `AGENTS.md`/`invariants.md` passages touched are unchanged since `2.9.0`.

## 5. Risks & open questions

- **C1, C2, C3 (GOAL) are open for the foreman.** The plan builds C1's proposal (in place, same
  signature). If the foreman picks a new name instead, P1 adds that classmethod with this exact body
  and leaves `cancel_all` as it is, and R1 to R5 are read against the new name; the GOAL is amended
  first to fix the name.
- **Behaviour change in a patch release** for a Python API caller that relied on re-cancelling a
  completed task. None is known; the squash note says it plainly.
- **Downstream adoption**: the plugin and `hypershell-mcp` must require HyperShell 2.9.1 or later
  before dropping their own copies (their cycles, not this one).

## 6. Verification strategy

- **P1 (SQLite, unit)**, in `tests/test_contended_recovery.py` beside the cancel tests:
  - a task completed with a result, then `cancel_all([its id])`: returns `[]`, row unchanged
    (`exit_status`, `completion_time`, `client_host`), `cancel` returns false;
  - a mix — completed, failed, already cancelled, scheduled in flight, unscheduled — returns exactly
    the last two in the order given, and every row reads as expected;
  - the race: the cancel's first write lost at the driver while the row is completed meanwhile
    (`lose(id, 1, meanwhile=complete)`): the result survives, the id is not returned, no WARNING;
  - the existing cancel tests (re-run, bound, one UPDATE per row, gone row raises) pass unchanged.
  - CLI-level drive is not applicable (no command calls `cancel_all`); the research probe script,
    run in a `temp_site`, shows the completed row kept.
- **P2 (PostgreSQL)**, in `tests/test_contended_write.py` beside `test_contended_cancel_lands`: the
  holder writes a result (`completion_time`, `exit_status 0`) under its row lock; the cancel waits,
  the holder commits; the row keeps the result and the call returns `[]`. Runs with
  `HS_TEST_POSTGRES` set (local PostgreSQL); skipped otherwise, like the module.
- Both phases also run `tests/test_writeback.py`, `tests/test_dispatch_staged.py` and
  `tests/test_cluster_nodb_finish.py`, which cancel unfinished rows.

---

*Backing research: [`research/00-digest.md`](research/00-digest.md).*
