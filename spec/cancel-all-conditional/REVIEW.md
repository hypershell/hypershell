# REVIEW — `Task.cancel_all` overwrites a result that lands before it

> Adversarial QA by `hs-review`: a blind correctness pass against [`GOAL.md`](GOAL.md) and the
> AGENTS.md invariants only. Every finding cites an executed command.

- **Reviewed commit:** 0c835eae  ·  **Base:** develop  ·  **Date:** 2026-11-29
- **Verdict:** changes-requested (docstring only)
- **Cycle:** 1 of ≤3

## Verification run

- Every test file that calls a cancel path → 120 passed; `tests/test_contended_write.py` → 45 passed,
  1 skipped (hs283 template), under TimescaleDB community and plain PostgreSQL.
- Reviewer probes outside the repo: SQLite 8 passed (duplicates, empty and reversed lists, complete
  plus gone, contention at the bound, a locked database, a failed task awaiting retry); PostgreSQL 8
  passed under both providers (mixed rows, row locks held by a cancel, a revert, a DELETE, a
  rolled-back result, a waiting result, forced skips at and past the bound).
- On a `git archive 2.9.0` tree: the fix plus tests pass (SQLite 13, PostgreSQL 7); the new tests
  alone fail there (4 SQLite, 1 PostgreSQL), so they catch the bug.
- Callers: nothing in `src/` calls `cancel_all`/`cancel` but `Task.cancel`; `hs update --cancel` is
  untouched; `hypershell-mcp` does not call `cancel_all`.

## Requirement → evidence matrix

| R | Status | Evidence |
|---|---|---|
| R1 | ✅ | completed-then-cancel and mixed tests; PG mix probe; duplicate-of-complete probe |
| R2 | ✅ | unscheduled and in-flight rows stamped, both times set (SQLite, PG) |
| R3 | ✅ | `..._landed_meanwhile[lost,waited]`; PG `test_contended_cancel_keeps_a_result` (real row lock) |
| R4 | ✅ | gone row raises `StaleDataError` and rolls back; re-runs bounded by `CONTENDED_RERUNS` |
| R5 | ⚠️ L1 | order kept, duplicates returned once, `cancel` false for complete or contended |
| R6 | ✅ | the three required tests present and passing |
| R7 | ✅ | `AGENTS.md` and `invariants.md` §1 agree with the code |

Unmapped changes: the seed and ROADMAP status flips only.

## Findings

### [LOW/CONFIRMED] L1 — the docstrings' version floor is wrong for the 2.10 line
- **Where:** `src/hypershell/data/model.py:1762-1763`, `:1778-1779`.
- **Failure scenario:** they say callers "require HyperShell 2.9.1 or later", but 2.10.0a1 sorts above
  2.9.1 and still overwrites; a plain version comparison accepts it.
- **Evidence:** `git show 2.10.0a1:src/hypershell/data/model.py` shows the unconditional call;
  `Version('2.10.0a1') >= Version('2.9.1')` → True.

### [LOW/CONFIRMED] L2 — the `ROADMAP.md` hunk does not apply to tag 2.9.0
- **Where:** `ROADMAP.md:408` (bookkeeping). Every other file applies to 2.9.0.
- **Handling:** drop that hunk when the fix is cherry-picked onto `master` for 2.9.1; no change here.

Not a finding: a failed task awaiting retry is complete, so `cancel_all` no longer stops its retry
(R1 requires this); `hs update --cancel` still reaches such rows.

## Human-gate triggers

- **Triggered:** L1 is CONFIRMED in `data/model.py` (docstrings only).

## Review cycle 2 — approved (2026-11-29)

- **Mode:** remediation verification by the foreman, under the maintainer's sign-off of 2026-11-29
  on L1 (docstring-only): 8fa71ddf changes the two docstrings to name 2.9.1 in the 2.9 series or
  2.10.0a2 and later, with 2.10.0a1 named as overwriting. No code changed; `tests/test_contended_recovery.py`
  passes. L2 is handled at the 2.9.1 cherry-pick (the `ROADMAP.md` hunk dropped).
