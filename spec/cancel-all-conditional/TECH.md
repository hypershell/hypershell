---
slug: cancel-all-conditional
title: Task.cancel_all leaves a completed task as it is
kind: fix
appetite: small
status: blocked
branch: fix/cancel-all-conditional
base: develop
current_phase: done
last_updated: '2026-11-29'
phases:
- id: P1
  name: Conditional cancel by id, docstrings, write-path statement, SQLite tests
  status: done
  satisfies:
  - R1
  - R2
  - R3
  - R4
  - R5
  - R6
  - R7
  depends_on: []
  parallel: false
  hammerable: false
  hill: uphill
  verify: uv run pytest -v tests/test_contended_recovery.py tests/test_writeback.py
    tests/test_dispatch_staged.py tests/test_cluster_nodb_finish.py
- id: P2
  name: 'PostgreSQL: a result landing under the cancel''s row lock survives'
  status: done
  satisfies:
  - R3
  - R6
  depends_on:
  - P1
  parallel: false
  hammerable: false
  hill: uphill
  verify: HS_TEST_POSTGRES=${HS_TEST_POSTGRES:-postgresql+psycopg://postgres:postgres@localhost:5432/postgres}
    uv run pytest -v tests/test_contended_write.py -k cancel
review:
  last_reviewed_commit: 0c835eae0ae4a220cb311be416f35afbd98ad659
  verdict: changes-requested
  blocked_reason: 'review cycle 1: L1 docstring version floor (data/model.py, human
    gate)'
  cycle: 1
---
# TECH.md — `Task.cancel_all` leaves a completed task as it is

The **context engine and finite-state machine** for building this fix. The YAML frontmatter above
is the resume ground-truth (read it with
`uv run python .agents/factory/bin/next_phase.py spec/cancel-all-conditional/TECH.md`); the
per-phase checklists below are the work. `hs-build` executes the next actionable phase, runs its
`verify:` command, updates state via `uv run python .agents/factory/bin/set_phase.py …`, and makes
one atomic code+state commit.

- **Vision / requirements (locked):** [`GOAL.md`](GOAL.md) — R-IDs are the contract.
- **Authoritative design:** [`PLAN.md`](PLAN.md).
- **Backing research:** [`research/00-digest.md`](research/00-digest.md) + one brief.

**Gate before build.** GOAL C1 to C3 were ruled by the foreman on 2026-11-29 (`a0cc617d`), all as
proposed: in place, the 2.9.0 signature kept, docstrings saying callers require 2.9.1 or later.

**Cherry-pick to 2.9.1.** This branch is cherry-picked onto `master` (tag `2.9.0`). Every file it
touches is identical in `2.9.0` in the regions touched (PLAN §4); keep it that way.

## Frontmatter field reference

- `status` (top): `planned | in_progress | blocked | in_review | done`
- `appetite`: `small | big`.
- phase `status`: `pending | in_progress | done | blocked`
- `satisfies`: GOAL R-IDs this phase delivers.
- `depends_on`: phase ids that must be `done` first.
- `parallel`: false: `data/model.py` is coupled core.
- `hammerable`: false: both phases are correctness phases.
- `hill`: `uphill` → `crest` → `downhill`.
- `attempts`: durable failed-verify counter.
- `verify`: the exact command that proves the phase.
- `review.cycle`: completed review passes.

## Conventions (apply to every phase)

- Commit conventions, code style, and load-bearing invariants come from
  [`AGENTS.md`](../../AGENTS.md). Invariants touched: §1, §2, §6, §12
  ([`.agents/factory/invariants.md`](../../.agents/factory/invariants.md)).
- One phase per `hs-build` invocation; one atomic commit with the code and the `TECH.md` state
  change, subject `[fix] Build cancel-all-conditional P<n>: …`. **No `Co-Authored-By`.**
- No command-line change; `hs update --cancel` is not touched.

---

## Phase P1 — Conditional cancel by id, docstrings, write-path statement, SQLite tests
**Satisfies:** R1, R2, R3, R4, R5, R6 (SQLite), R7 · **Depends on:** —
**Goal:** `Task.cancel_all` skips a row with `completion_time` set, in the UPDATE itself, and
returns exactly the ids it cancelled (PLAN 2.1 to 2.3).

- [x] `Task.cancel_all`: `pending=True, strict=True` on its `__write_rows` call; nothing else in the
      call changes.
- [x] Docstrings of `cancel_all` and `cancel` (PLAN 2.2).
- [x] `AGENTS.md` and `.agents/factory/invariants.md` §1: `cancel_all` among the writes conditional
      on `completion_time IS NULL`, still strict on a gone row (PLAN 2.3), the two in lockstep.
- [x] Tests in `tests/test_contended_recovery.py`, `@mark.unit`: completed then cancelled (result
      kept, `[]`, `cancel` false); the mix (exactly the unfinished ids, in order, every row as
      expected); the race through `driver.lose(id, 1, meanwhile=complete)` (result kept, not
      returned, no WARNING). Existing cancel tests unchanged and passing.
      *Built:* the race test is parametrized over `lose(…, meanwhile=…)` (the write missed, then
      looked up) and `waits(…)` (the write ran after the result committed, its own WHERE deciding);
      each new test also pins the statements (`cancel` alone for an unfinished row, `cancel` then one
      `SELECT` for a complete one). All four fail on the pre-fix code.
- **Verify:** `uv run pytest -v tests/test_contended_recovery.py tests/test_writeback.py tests/test_dispatch_staged.py tests/test_cluster_nodb_finish.py`;
  and the research-01 probe in a `temp_site` (the completed row keeps `exit_status 0`).
- **Touches:** `src/hypershell/data/model.py`, `AGENTS.md`, `.agents/factory/invariants.md`,
  `tests/test_contended_recovery.py`.

## Phase P2 — PostgreSQL: a result landing under the cancel's row lock survives
**Satisfies:** R3, R6 (PostgreSQL) · **Depends on:** P1
**Goal:** on a real row lock, a result committed by the holder while the cancel waits is kept.

- [x] `tests/test_contended_write.py`: beside `test_contended_cancel_lands`, a holder that writes
      `completion_time` and `exit_status 0` under its lock; the cancel (`Task.cancel_all([id])`)
      returns `[]` with no error, and the row keeps the holder's result.
      *Built:* `test_contended_cancel_keeps_a_result`, the holder writing `RESULT_SQL` on a
      dispatched row; also asserts the dispatch stamp kept, the DEBUG "already complete" line and no
      WARNING. Passes under `timescale` (community) and plain `postgres`; fails on the pre-fix code.
- **Verify:** `HS_TEST_POSTGRES=${HS_TEST_POSTGRES:-postgresql+psycopg://postgres:postgres@localhost:5432/postgres} uv run pytest -v tests/test_contended_write.py -k cancel`
  (the test must run, not skip: check the summary).
- **Touches:** `tests/test_contended_write.py`.

---

## How `hs-build` drives this

1. `next_phase.py` prints the next actionable phase.
2. Pre-flight: clean tree, on `branch`, `base` reachable.
3. Execute every `[ ]` in the phase (consult `PLAN.md` / `research/` for detail).
4. Run the phase's `verify:` command — never advance on a checkbox alone.
5. Amend this file if reality diverges (note it in the commit body). STOP and escalate only on a
   `GOAL.md` contradiction.
6. Mark the phase `done`, advance `current_phase`, `--touch`; one `[fix]` commit; stop and report.
