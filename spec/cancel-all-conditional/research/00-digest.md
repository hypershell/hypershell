# 00 — Digest

One brief, written by the planning agent itself: the change is in `data/model.py`, a
high-blast-radius file, so the write path's exact contract is pinned before design
([`01`](01-cancel-write-path.md)), but the question is narrow enough for one read.

## Findings

1. The defect reproduces on `develop`: a completed row is overwritten and its id returned; an
   already-cancelled row is restamped.
2. The conditional form already exists: `__write_rows(pending=True, strict=True)` is the
   `completion_time IS NULL` UPDATE with the gone-row raise, the contended re-run on a fresh read,
   and the bounded warning, exactly R1 to R4.
3. No caller in `src/` or the test suite depends on overwriting a completed row.
4. Both race orders can be tested: SQLite through the driver-level loss with a change made
   meanwhile, PostgreSQL through a held row lock.

## Decisions (each traced in PLAN)

- **D1** — `cancel_all` passes `pending=True, strict=True`; values, prefix, path and consequence
  text unchanged (C1 proposal: in place, same signature).
- **D2** — Docstrings of `cancel_all` and `cancel` state what is returned and how a caller tells a
  row left out because complete from one left out at the contention bound (C2 proposal).
- **D3** — `AGENTS.md` and `invariants.md` §1 move `cancel_all` into the conditional-write list,
  still strict on a gone row (R7).
- **D4** — Tests: SQLite unit tests in `tests/test_contended_recovery.py` beside the existing
  cancel tests; one PostgreSQL test in `tests/test_contended_write.py` beside
  `test_contended_cancel_lands`.
