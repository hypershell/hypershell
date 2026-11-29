# REVIEW — Captured output for millions of tasks: one I/O layer, destinations by URL

> Adversarial QA by `hs-review`, run in an isolated/clean context. The correctness pass grades the
> branch diff against [`GOAL.md`](GOAL.md) + the AGENTS.md invariants **only** — it does not see
> `PLAN.md`/`TECH.md` (avoids grading-its-own-homework / plan-sycophancy). Every finding cites an
> **executed** command, not an assertion.

- **Reviewed commit:** 7773d6d4  ·  **Base:** develop  ·  **Date:** 2026-11-28
- **Verdict:** changes-requested
- **Cycle:** 1 of ≤3 — mirrors `review.cycle` in `TECH.md`

Contract drift check: `GOAL.md` moved once after shaping, in bb48aaf7 (the foreman's
plan-time clarifications of 2026-11-27, under the maintainer's delegated GOAL sign-off). No R-ID
text changed; the review grades the GOAL as of that commit.

## Verification run

- Full suite, serial, py3.14, `s3` + `postgres` extras, no `HS_TEST_POSTGRES` → 6022 passed,
  448 skipped, 0 failed (47m58s). The diff does not touch `data/`.
- The branch's own and touched test files → 368 passed, 1 skipped.
- `sphinx-build -q -E -W docs …` → exit 0.
- CLI drives in throwaway sites (`temp_site.sh`): sharded capture, flat 2.9 rows written by
  develop's code and read by the branch, binary bytes through `hs info --stdout/--stderr/--perf`,
  exit 3 for a bad destination from `hs client`, `hs cluster` and `hs relay`, `_env`/`_eval`
  forms of `task.output` (F1), and `$TASK_OUTPATH` without `--capture` against develop (F2).
- `--collect-only -m "not unit and not integration"` → 0 collected (every new test is marked).
- Start-up import check with boto3 shadowed → boto3/botocore not imported.

## Requirement → evidence matrix

| R-ID | Implemented by | Verified how | Status |
|------|----------------|--------------|--------|
| R1 | `core/io` (`Destination`, registry); `TaskExecutor` uses only `core.io` | grep of `src/`; `test_io.py` | ✅ |
| R2 | `task.output`; `HYPERSHELL_TASK_OUTPUT` handover; relay `capture`/`output` | `client_launch` argv/env probes; default sharded capture probe; exit-3 probes | ⚠️ F1 |
| R3 | two-level shards on the id's trailing hex; flat fallback | probe `lib/task/ee/6a/`; develop-written flat rows read back byte-exact | ✅ |
| R4 | `core/io/s3.py`; `PUT_OUTPUT` failure path | `test_cluster_capture_to_missing_bucket`, `test_upload_failure_keeps_spool` | ✅ |
| R5 | `hs info`/`hs run` stream the row's locator | binary probe; `test_cluster_capture_to_s3`, `test_run_prints_captured_bytes`, `test_relay_site_output_read_upstream` | ✅ |
| R6 | `SpoolKeeper`, `task.spool_keep` | `test_spool_keep.py`, `test_cluster_s3_failure_keeps_spool`; key probes | ✅ (F5) |
| R7 | relay passes destination to site clients | `test_relay_site_output_read_upstream` (moto), `test_relay_launch.py` | ✅ |
| R8 | locators in existing columns | empty diff over `data/`, `core/queue.py`, `core/codec.py`, `server.py`, `core/heartbeat.py` | ✅ |
| R9 | `config.rst` Captured Output and pages listed below, 2.10.0 markers | `-W` build | ✅ (F3) |

Unmapped changes: none of substance (CI `[s3]` install, moto/flask test deps, `AGENTS.md` module
map, `TASK_CSVPATH` documented).

## Findings

### [MEDIUM/CONFIRMED] F1 — `task.output_env` / `task.output_eval` are silently ignored
- **Where:** `src/hypershell/core/io/__init__.py:175` (`configured_destination`)
- **Failure scenario:** `base.task.get('output', …)` bypasses cmdkit's `_env`/`_eval` resolution,
  which `docs/security.rst` documents for any setting. A deployment that sets
  `output_env = "MYDEST"` gets no error, and output stays in the spool; a relay so configured never
  captures.
- **Evidence:** probe printed `attr output: 's3://bkt/run/'`, `configured_destination: None`;
  `hs cluster --capture` with `output_env` left `dest/` empty, while `HYPERSHELL_TASK_OUTPUT` put 2
  files there.
- **Touches:** R2.

### [MEDIUM/CONFIRMED] F2 — `$TASK_OUTPATH` without `--capture` now names a missing directory (regression)
- **Where:** `src/hypershell/client.py:584-587` (`task_env`), `core/io` `spool_path`
- **Failure scenario:** the shard directories are created only by `open_spool` when capturing. A
  task that writes `$TASK_OUTPATH` itself without `--capture` fails with exit status 1; on develop
  it succeeds.
- **Evidence:** branch: `/bin/sh: …/task/35/a6/<id>.out: No such file or directory`,
  `exit_status 1`; develop (`git archive develop src`): exit_status 0, file written.
- **Touches:** behaviour preservation (R2's "default to today's behaviour").

### [LOW/CONFIRMED] F3 — reference entry says S3 keys are sharded
- **Where:** `docs/_include/config_param_ref.rst`, `.output` entry
- **Evidence:** `test_cluster_capture_to_s3` asserts `s3://hs-test/0/<id>.out`; `config.rst` says
  `<prefix>/<id>.out`.
- **Touches:** R9 (wording).

### [LOW/CONFIRMED] F4 — shutdown order in the ground-truth docs is stale
- **Where:** `AGENTS.md:345`, `.agents/factory/invariants.md:203`
- **Evidence:** both say scheduler → executors → collector → heartbeat; the client now stops
  scheduler → executors → collector → keeper → heartbeat (placement correct).

### [LOW/PLAUSIBLE] F5 — least-privilege S3 policy defeats `spool_keep = 0`
- **Where:** `SpoolKeeper.remove` via `S3Destination.exists` (`head_object`); `docs/security.rst`
- **Failure scenario:** the docs advise write-only access for clients; HeadObject needs
  `s3:GetObject`, so the keeper keeps every file (fails safe for R6) and warns per file.
- **Evidence:** moto with `head_object` forced to 403 → spool kept, removed 0. The IAM premise is
  not reproducible under moto.

## Human-gate triggers

- **Triggered:** F2 is CONFIRMED in `client.py` (high-blast-radius core). Maintainer sign-off is
  required before remediation proceeds to `hs-publish`.

## Review cycle 2 — changes-requested (2026-11-29)

- **Mode:** remediation verification (foreman's scoping): each cycle-1 finding reproduced on
  7773d6d4 and re-checked at c14a8e08, plus a blind hunt over `git diff 7773d6d4 c14a8e08`.
- **Maintainer sign-off (2026-11-29):** F2 fix by creating the shard directory per task; F5 resolved
  by documentation (clients need `s3:PutObject` and `s3:GetObject`), the keeper's check kept.
- **Runs:** touched tests and neighbours (py3.14, `s3`) → 537 passed, 1 skipped; `sphinx-build -W`
  → exit 0; tree clean.

### Cycle-1 findings

F1 fixed for in-process clients (API and `hs cluster` probes: old → `None`, 0 files; HEAD → resolved,
4 files; precedence, unset `_env` and failing `_eval` → exit 3 naming the source). F2 fixed (old exit
1, HEAD exit 0). F3, F4, F5 fixed (text and code checked; `core/io/s3.py` unchanged).

### [MEDIUM/CONFIRMED] N1 — a destination given by `_env`/`_eval` kills launched and relay site clients
- **Where:** `src/hypershell/core/io/__init__.py:198-205` (`_task_setting`); handover
  `cluster/launch.py:262`, inherited environment `launch.py:136`.
- **Failure scenario:** the parent resolves the variant and hands over `HYPERSHELL_TASK_OUTPUT`, but
  the child also inherits `HYPERSHELL_TASK_OUTPUT_ENV`/`_EVAL` (not scrubbed by the launch, the
  relay's fence, or `--ssh --env`). cmdkit sees two variants in one layer and `_task_setting` makes
  that fatal: every client exits 3, `ClusterLaunchError`, no task runs. Before c14a8e08 the tasks ran
  (spooled). The error names only `HYPERSHELL_TASK_OUTPUT` and drops the cause.
- **Evidence:** `hs cluster tasks.in --capture --launcher env -N1` with `HYPERSHELL_TASK_OUTPUT_ENV`
  → client `ConfigurationError: task.output could not be resolved: AttributeError`, rc 5; plain
  handover control → rc 0. Relay site env built as `fence_site`/`ClientLaunch.start` → `hs client
  --capture` rc 3. SSH argv carries both words.
- **Touches:** R2, R7. Tests missed it (local mode; relay test checks only the added env).

### [LOW-MEDIUM/CONFIRMED] N2 — without capture, every task now creates a shard directory
- **Where:** `client.py:933` (`prepare_spool`), `core/io/__init__.py:232-246`,
  `tests/test_capture.py:103` (assertion loosened from "no paths" to "no files").
- **Failure scenario:** R2 says with capture off nothing is written; 500 tasks without capture leave
  719 empty directories (up to 65,792 per site at scale, under the user's lib); develop and 7773d6d4
  leave 0.
- **Evidence:** `hs cluster -N8` over 500 `true` tasks, no capture → HEAD 719 dirs, 0 files;
  7773d6d4 and develop 0 dirs.
- **Touches:** R2.

### Human-gate triggers (cycle 2)

- **Triggered:** N2 is CONFIRMED in `client.py` and revises the F2 fix the maintainer signed off.

## Review cycle 3 — approved (2026-11-29)

- **Mode:** fresh blind pass over the full spec-excluded diff at 1fc4d951, after the maintainer's
  direction of 2026-11-29: the CLI ruling (`AGENTS.md`, invariants §10), R2 and R7 amended to
  `--capture -o`, a configured destination turning capture on, and the N1/N2 remediation (02ee18cc).
- **Runs:** branch tests plus `test_cluster_launch` and `test_config_*` → 664 passed, 1 skipped;
  neighbours → 500 passed; `sphinx-build -W` → exit 0; every new test marked. CLI matrices in
  throwaway sites for `hs cluster` (local, launcher, autoscaling, emulated ssh), `hs client` and
  `hs relay`; a 2.9.0 client handed `--capture -o` is refused and `hs cluster` exits 5, as documented.
- **Earlier findings:** F1–F5, N1 and N2 all still fixed.
- **CLI invariant:** every CLI change in the diff is one approved in GOAL's Clarifications; none
  unapproved.
- **R1–R9:** all met with executed evidence.

### [LOW/CONFIRMED] L1 — the docs did not say the `s3` extra is needed where `hs cluster`/`hs relay` starts
- **Where:** `core/io/s3.py:235-238` (`check` requires boto3), reached from `ClusterApp.check_args` and
  `RelayApp.output`; `docs/config.rst`, `docs/install.rst`.
- **Evidence:** boto3 shadowed; `hs cluster … --launcher=srun --capture -o s3://bkt/x/` → `Missing
  optional dependency "boto3"`, rc 5. Failing early is intended; only the wording was short.
- **Remediation:** documentation only, by the foreman after the review (edb6b358); `-W` build exit 0.
  Not re-reviewed, given its size.

Observed, not a finding: `-o merged.txt --monitor` with `task.output` set keeps capture off but pushes
the monitor CSV to `task.output`, on `hs client` and `hs cluster` alike, as the docstrings describe.

### Human-gate triggers (cycle 3)

- None: no CONFIRMED finding in the high-blast-radius core.
