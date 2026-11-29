# 01 — The cancel write path, and the conditional form it already has

Read and probed by the planning agent on 2026-11-29, `develop` `5ce43299`.

## Probe

Throwaway site, SQLite, the worktree's source on `PYTHONPATH`. Three tasks: one completed
(`exit_status 0`, `completion_time` five minutes ago, `client_host host-a`), one cancelled by
`Task.cancel`, one unscheduled. Then `Task.cancel_all([completed, cancelled, unscheduled])`:

- the completed row read `exit_status -1`, `completion_time` now (restamped);
- the call returned all three ids;
- the already-cancelled row's `completion_time` was restamped.

## Mechanism

- `Task.cancel_all` (`data/model.py:1746-1764`) calls `Task.__write_rows(ids, {schedule_time,
  completion_time, exit_status}, 'cancel', 'task not cancelled', prefix='c_')` with no condition:
  each row's UPDATE matches by `id` alone. `Task.cancel` (`:1766-1769`) is `cancel_all([id]) == [id]`.
- `__write_rows` (`:1358-1482`) already implements the wanted behaviour under `pending=True`,
  `strict=True`, the form `confirm_all` uses by default:
  - `__row_statements(..., condition='pending')` (`:1288-1335`) builds the UPDATE with
    `completion_time IS NULL` in its WHERE, and a lookup SELECT by `id` that reads
    `completion_time`;
  - a write that matched nothing is looked up: no row → `StaleDataError` (because `strict`), and the
    whole call is rolled back; a row with `completion_time` set → DEBUG `Ignored cancel for task
    (<id>) - task already complete`, skipped, never re-run, never an error; a row still pending →
    re-run, at most `CONTENDED_RERUNS`, then the WARNING `Contended cancel write did not land …
    - task not cancelled` and left out;
  - the ids are returned in the order given (`landed`), one transaction, one commit.
- So R1 to R5 are met by passing `pending=True, strict=True` and correcting the docstrings; the
  statements stay one UPDATE per row, cached per column set, condition and prefix.
- The other writers are unchanged: `apply_results` still classifies a result arriving after a
  cancel as STALE (the cancel restamps `schedule_time`); `revert_staged`, the eviction revert, the
  dispatch stamp and the retry mark already skip a cancelled row.

## Callers

- In `src/`: only `Task.cancel`. Nothing in the server, client or CLI calls `cancel_all`
  (`hs update --cancel` goes through `update_matching`/`update_selected` with its own filter).
- Tests: `tests/test_contended_recovery.py` (`:1174-1246`: re-run, bound, one UPDATE per row, gone
  row raises), `tests/test_contended_write.py` (`:622`, PostgreSQL row-lock contention),
  and `Task.cancel` on unfinished rows in `test_writeback.py`, `test_dispatch_staged.py`,
  `test_cluster_nodb_finish.py`, `test_topology_server.py`. None cancels a completed row, so none
  should change; the gone-row test still raises (strict).
- External: `hypershell-mcp` (`backend.py`, `cancel_unfinished`, its own conditional UPDATE) and
  `nf-hypershell` (`bridge.py`, `cancel_all`, its own conditional UPDATE in chunks of 500). Neither
  calls `Task.cancel_all` today.

## Test machinery available

- `tests/test_contended_recovery.py::DriverContention` loses a write at the driver and can run
  another writer's change at the task's first write (`lose(task_id, count, meanwhile=…)`), on
  SQLite. A cancel whose first write is lost while the row is completed meanwhile is the race of R3,
  reproducible without PostgreSQL. Its classifier names a statement `cancel` by its SET columns, so
  the conditional WHERE does not change what it counts.
- `tests/test_contended_write.py::contend` holds a row lock in another PostgreSQL transaction
  (`HS_TEST_POSTGRES`), runs the write, then commits the holder; a holder that writes a result is
  the race on a real database.

## 2.9.0 divergence

`git diff 2.9.0 develop` is empty for `src/hypershell/data/model.py`,
`tests/test_contended_recovery.py`, `tests/test_contended_write.py`. In `AGENTS.md` and
`.agents/factory/invariants.md` the passages naming `cancel_all` (AGENTS.md about 655-680,
invariants.md §1 lines 24-64) are unchanged; their divergent hunks are elsewhere.
