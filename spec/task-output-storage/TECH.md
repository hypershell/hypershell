---
slug: task-output-storage
title: 'Captured output for millions of tasks: one I/O layer, destinations by URL'
kind: feature
appetite: big
status: in_review
branch: feature/task-output-storage
base: develop
current_phase: done
last_updated: '2026-11-29'
phases:
- id: P1
  name: 'core.io with file:// end to end: sharded spool, row-locator retrieval, binary-safe'
  status: done
  satisfies:
  - R1
  - R3
  - R5
  - R8
  depends_on: []
  parallel: false
  hammerable: false
  hill: uphill
  verify: uv run pytest -v tests/test_io.py tests/test_capture.py tests/test_client.py
    tests/test_task_wire.py && .agents/factory/bin/temp_site.sh sh "$PWD/spec/task-output-storage/drive/capture_drive.sh"
    file
- id: P2
  name: 'task.output destination: per-task template, PUT_OUTPUT push, start-time refusal,
    launch handover'
  status: done
  satisfies:
  - R1
  - R2
  depends_on:
  - P1
  parallel: false
  hammerable: false
  hill: uphill
  verify: uv run pytest -v tests/test_io.py tests/test_capture.py tests/test_cluster_launch.py
    tests/test_config_schema.py tests/test_bounded_table.py tests/test_env_config.py
    && .agents/factory/bin/temp_site.sh sh "$PWD/spec/task-output-storage/drive/capture_drive.sh"
    destination
- id: P3
  name: 's3:// backend extracted from turso P5: upload, failure keeps the spool, stream
    back'
  status: done
  satisfies:
  - R4
  - R5
  depends_on:
  - P2
  parallel: false
  hammerable: false
  hill: uphill
  verify: uv run pytest -v tests/test_io_s3.py tests/test_io.py tests/test_capture.py
- id: P4
  name: 'Spool keeper: task.spool_keep count policy, delete only recorded and confirmed
    copies'
  status: done
  satisfies:
  - R6
  depends_on:
  - P2
  parallel: false
  hammerable: false
  hill: uphill
  verify: uv run pytest -v tests/test_spool_keep.py tests/test_io.py tests/test_capture.py
    tests/test_client.py tests/test_client_return.py tests/test_bounded_table.py &&
    .agents/factory/bin/temp_site.sh sh "$PWD/spec/task-output-storage/drive/capture_drive.sh"
    keep
- id: P5
  name: 'Relay: site clients capture to the relay''s destination; upstream hs info
    reads s3 output'
  status: done
  satisfies:
  - R7
  - R2
  depends_on:
  - P3
  parallel: false
  hammerable: false
  hill: uphill
  verify: uv run pytest -v tests/test_relay_output.py tests/test_relay_launch.py tests/test_relay_fsm.py
    tests/test_cluster_launch.py
- id: P6
  name: 'Docs: Captured Output page, relays, security and install; full regression'
  status: done
  satisfies:
  - R9
  depends_on:
  - P4
  - P5
  parallel: false
  hammerable: false
  hill: uphill
  verify: uv run --python 3.12 --group docs sphinx-build -W --keep-going -q -E -b
    html docs docs/_build/html && uv run pytest -v tests/test_io.py tests/test_io_s3.py
    tests/test_capture.py tests/test_spool_keep.py tests/test_relay_output.py tests/test_cluster_launch.py
    tests/test_config_schema.py tests/test_bounded_docs.py tests/test_completions.py
review:
  last_reviewed_commit: c14a8e08dcf4dbb79770510722a4e9bfd361cdd4
  verdict: changes-requested
  blocked_reason: ''
  cycle: 2
---
# TECH.md — Captured output for millions of tasks: one I/O layer, destinations by URL

The **context engine and finite-state machine** for building this feature. The YAML
frontmatter above is the resume ground-truth (read it with
`uv run python .agents/factory/bin/next_phase.py spec/task-output-storage/TECH.md`); the per-phase
checklists below are the work. `hs-build` executes the next actionable phase, runs its
`verify:` command, updates state via
`uv run python .agents/factory/bin/set_phase.py …`, and makes one atomic code+state commit.

- **Vision / requirements (locked):** [`GOAL.md`](GOAL.md) — R-IDs are the contract.
- **Authoritative design:** [`PLAN.md`](PLAN.md) (decisions D1–D13 in §2.1).
- **Backing research:** [`research/00-digest.md`](research/00-digest.md) + briefs `01`–`04`.

## Frontmatter field reference

- `status` (top): `planned | in_progress | blocked | in_review | done` (`done` is stamped by
  `hs-publish` after confirmation, just before landing — the terminal state of the retained record)
- `appetite`: `small | big` — caps phase count and build-iteration budget (circuit breaker).
- phase `status`: `pending | in_progress | done | blocked`
- `satisfies`: GOAL R-IDs this phase delivers (traceability anchor for `hs-review`).
- `depends_on`: phase ids that must be `done` first (a phase is actionable only when met).
- `parallel`: `true` only for genuinely independent, non-coupled work (leaf `task.py` apps, docs,
  tests). The coupled core (`data/model.py`, `server.py`, `client.py`, `core/*`) is always `false`.
- `hammerable`: `false` marks a correctness/security phase that scope-hammering must **never** cut.
- `hill`: `uphill` (still figuring it out) → `crest` (unknowns resolved) → `downhill` (just
  executing). A phase stuck `uphill` across builds is a raised hand → escalate to the human.
- `attempts`: durable failed-verify counter (absent = 0), bumped by `set_phase.py --phase P<n>
  --record-attempt` on every red verify gate; `next_phase.py` warns at ≥3 — the circuit breaker
  runs on this file, not on session memory.
- `verify`: the exact command that proves the phase (prefer driving the real CLI, not just tests —
  wrap CLI drives in `.agents/factory/bin/temp_site.sh sh -c "…"` so they hit a throwaway site,
  never the developer's real database).
- `review.cycle`: completed review passes, auto-incremented by every `set_phase.py --verdict …`;
  REVIEW.md's "Cycle {n}" mirrors it and the ≤3-cycle bound is graded against it.

## Conventions (apply to every phase)

- Commit conventions, code style, and load-bearing invariants come from
  [`AGENTS.md`](../../AGENTS.md) — it is the constitution. Consult
  [`.agents/factory/invariants.md`](../../.agents/factory/invariants.md) for the curated footgun
  checklist relevant to this change (§2, §5, §6, §7, §10, §11, §12 here; PLAN §3).
- One phase per `hs-build` invocation by default; one atomic commit containing **both** the code and
  the `TECH.md` state change. Branch commit subjects follow the house style `[feature] Build
  task-output-storage P<n>: …` (no `WIP:` prefix) — squashed into the single PR-title commit at
  `hs-publish`.
- **No `Co-Authored-By` trailer** (repo convention; overrides the AGENTS.md default).
- A CLI/feature change updates `docs/_include/*.rst` help snippets and `share/` completions **in the
  same commit**. A user-visible change also updates its prose page, marked `.. versionadded::` /
  `.. versionchanged::` with `2.10.0`; its user-facing note goes in the PR's squash commit body,
  which `hs-publish` drafts (`AGENTS.md` § Docs). Docs examples use top-level commands only
  (`hs list/info/wait/run/update`), never pass a key on the command line (`HYPERSHELL_SERVER_AUTH`
  or `server.auth`), and name no cluster or site.
- No source comment carries an R-ID, phase id or decision id.
- Tests that pin `launch.env` or the Open MPI forward list exactly, and every new test, run with
  `HYPERSHELL_TASK_OUTPUT` and `HYPERSHELL_TASK_SPOOL_KEEP` unset (`monkeypatch.delenv`), and every
  S3 test with P5's `aws_env` fixture (dummy keys, AWS files at `/dev/null`, IMDS off). No test
  reaches a real store.

---

## Phase P1 — core.io with file:// end to end
**Satisfies:** R1, R3, R5, R8 · **Depends on:** —
**Goal:** every captured byte is written to a sharded spool and read back from the row's locator
through `core.io`, binary-safe, with 2.9 flat rows still readable. No destination key yet: the
spool is the output (PLAN D5).

- [x] `src/hypershell/core/io/__init__.py`: `Destination` ABC (`put`, `open`, `exists`, `delete`,
      `check`), registry (`register`, `scheme_of`, `backend_for`, `UnknownScheme`), module functions
      `put`/`open`/`exists`/`delete`, `spool_path(task_id, ext, root=None)` (D4:
      `<lib>/task/<id[-4:-2]>/<id[-2:]>/<id>.<ext>`), `open_spool(path)` (parents with `exist_ok`).
- [x] `src/hypershell/core/io/file.py`: `FileDestination` — `put` (D11; identity when the target is
      the spool), `open` (D12: path here → reader's flat `<lib>/task/<id>.<ext>` → SFTP stream from
      `host` via `core.remote.SSHConnection` `sftp.open(path, 'rb')`, no copy kept; `file://` and
      `file://localhost` URLs percent-decoded; `file://host/…` straight to SFTP), `exists`, `delete`.
      Add the small `SSHConnection.open_file(path)` helper in `core/remote.py` if needed.
- [x] `client.py`: `task_env()` names spool paths through `core.io.spool_path`; `start_task()` opens
      them through `core.io.open_spool` (no `open()`/`os.path` for output left in `TaskExecutor`).
- [x] `task.py`: `TaskInfoApp.print_file` streams `core.io.open(locator, host=client_host)` to
      `stream.buffer` (text-stream fallback decodes with `errors='replace'`); drop `remote_files`,
      `copy_remote_files` and the recomputed path properties; one-line errors for `UnknownScheme`,
      `FileNotFoundError`, paramiko `SSHException` (`runtime_error`). `hs run`/`hs wait` unchanged
      callers.
- [x] Tests: `tests/test_io.py` (unit: scheme parsing, shard layout and fan-out bound, file put/
      identity/atomic replace, open order with SFTP stubbed, exists/delete); `tests/test_capture.py`
      (integration: `hsx --capture` → sharded files; `hs info --stdout/--stderr/--perf` and `hs run`
      byte-for-byte on non-UTF-8 output; a hand-made 2.9 row with a flat path reads; no capture → no
      paths).
- [x] `spec/task-output-storage/drive/capture_drive.sh` with mode `file` (300 tasks with
      `--capture --monitor`, assert no directory under `lib/task` exceeds 256 entries at the top two
      levels, `hs info --stdout` of a binary task matches with `cmp`).
- [x] Docs: `docs/_include/config_task_env.rst` (`TASK_OUTPATH`/`ERRPATH`/`CSVPATH` name the sharded
      spool, `versionchanged:: 2.10.0`); `docs/_include/task_info_desc.rst` (reads the row's
      location, bytes unchanged) beside its `.. include::` marker in `docs/cli/task_info.rst`.
- *As built:* `core.io` also exposes `schemes()`, `shard()` and `spool_root()`; `check_template`
  landed here with the `file` backend's `check` (P2 wires it to the key). `hs run` gained the
  `SSHException` mapping beside `hs info`. `TASK_CSVPATH` was missing from the task-environment
  docs and is now listed. `hs info --stderr` writes to <stderr> as before.
- [x] **Review cycle 1 · F2 — `$TASK_OUTPATH` without `--capture` names a missing directory.**
      `core.io.prepare_spool(task_id, root=None)` makes the task's shard directory (`exist_ok`, one
      `makedirs` per task) and `TaskExecutor.start_task` calls it right after `task_env()`, whether
      or not the client captures; `task_env()` stays a pure builder (unit tests call it outside a
      site). A directory that cannot be made is logged at DEBUG and left to the task, as an
      unwritable spool root was on develop. Regression test
      `test_task_writes_its_spool_path_without_capture` (fails without the fix: exit_status 1);
      `test_no_capture_records_no_paths` now asserts no spooled *files* (empty shard directories
      are expected).
- *As built (review cycle 1):* the maintainer signed off on 2026-11-29 on remediating F2 in
  `client.py` (the human gate REVIEW.md raised for high-blast-radius core).
- [x] **Review cycle 2 · N2 — without capture, every task made a shard directory.** Per the
      maintainer's ruling (GOAL Clarifications, 2026-11-29), `task_env(task, slot, slot_count,
      capture=False, monitor=False)` names the sharded spool path only for a file the client writes
      (`TASK_OUTPATH`/`TASK_ERRPATH` under `capture`, `TASK_CSVPATH` under `monitor`) and otherwise
      the flat pre-2.10 path `<lib>/task/<id>.<ext>` (`core.io.flat_path`). The per-task
      `prepare_spool` call and the function itself are gone: a file the client writes is opened
      through `open_spool`, which makes its directories, and `<lib>/task/` exists already
      (`platform.py`). `test_no_capture_records_no_paths` again asserts nothing at all under
      `lib/task`; the F2 regression test now finds the file at the flat path and no shard directory;
      `test_task_paths_follow_what_is_captured` pins the per-file rule (`--monitor` alone).
- **Verify:** `uv run pytest -v tests/test_io.py tests/test_capture.py tests/test_client.py tests/test_task_wire.py && .agents/factory/bin/temp_site.sh sh "$PWD/spec/task-output-storage/drive/capture_drive.sh" file`.
- **Touches:** `src/hypershell/core/io/`, `src/hypershell/core/remote.py`, `src/hypershell/client.py`,
  `src/hypershell/task.py`, `tests/`, `docs/`.

## Phase P2 — task.output destination
**Satisfies:** R1, R2 · **Depends on:** P1
**Goal:** a configured `task.output` URL template sends each finished task's files to a `file://`
destination through `core.io.put`, the row records the locator, a bad template stops the command
at start, and launched clients receive the destination by environment (PLAN D1, D2, D9, D10).

- [x] Config: `[task] 'output': PARAM_UNSET` (`core/config.py`); `KEYS['task.output'] = T`,
      `EMPTY_UNSET` (`core/config_schema.py`); reference entry `.output` under `[task]` in
      `docs/_include/config_param_ref.rst` (`versionadded:: 2.10.0`) — same commit (§10).
- [x] `core.io.check_template(value)`: unset/empty → None; must start with a registered scheme or
      `/`; backend `check` (malformed root; `file://host` other than `localhost` refused);
      `ConfigurationError` naming the source by `blame` (exit 3).
- [x] `client.py`: `TaskState.PUT_OUTPUT` (next free value, `actions` entry); `TaskExecutor`/
      `TaskThread` take `destination`; `create_task` expands it after the resource check with
      `{id, attempt, group, client_host, slot, slot_count}` (failure or unregistered scheme → ERROR,
      spool kept, never `TASK_TEMPLATE_ERROR`); `wait_task` exit branch → `PUT_OUTPUT` when set;
      `put_output` per column: locator on success, spool path kept and `exit_status` untouched on
      any exception (ERROR names task, destination, cause); `ClientThread.__init__` resolves the
      template only when capturing.
- [x] `cluster/launch.py` `client_launch(..., output=None)`: `HYPERSHELL_TASK_OUTPUT` in the launch
      env, in the Open MPI forward list or the `-x` beside a user's, and one ssh export word whatever
      `--env` says; `RemoteCluster`/`AutoScalingCluster`/`SSHCluster`/`LocalCluster` take `output=`;
      `ClusterApp.check_arguments` resolves `config.task.output` once when capturing and passes it.
      Existing env-pinning tests `delenv` the variable; new tests assert the handover per mode and
      that the option floor test is unchanged.
- [x] Tests: `tests/test_io.py` (template checks), `tests/test_capture.py` (`task.output =
      file://<tmp>/out/{group}/` → sharded copies, row holds the destination path, spool kept;
      expansion failure keeps the spool path; unknown scheme exits 3 before any task runs),
      `tests/test_cluster_launch.py`.
- [x] Drive mode `destination`.
- [x] Docs: `docs/config.rst` "Captured Output" section begins (key, template fields, `file://`,
      sharding, `--capture`/`--monitor` still the switch, `-o`/`-e` unaffected); help snippets need no
      change (no option changed).
- *As built (amendment):* the start-time refusal is `core.io.configured_destination()` (reads
  `task.output`, wraps `check_template`'s `ValueError`/`UnknownScheme` in `ConfigurationError` named
  by `blame`; a backend's own `RuntimeError` passes as it is); `check_template` stays the pure check
  and also vets each expanded destination in `create_task` (an empty expansion is refused too).
  `LocalCluster` takes no `output=`: its clients run in-process and `ClientThread` resolves the key
  itself, so only the launching clusters (`RemoteCluster`, `AutoScalingCluster`, `SSHCluster`) take
  it, and pass it on only when `capture or monitor`. `ompi_env_list(*extra)` names the destination
  after the key; with a user `-x`, a second `-x HYPERSHELL_TASK_OUTPUT` follows the key's.
- [x] **Review cycle 1 · F1 — `task.output_env` / `task.output_eval` were ignored.**
      `configured_destination()` and `configured_spool_keep()` read their key through
      `core.io._task_setting()`, by attribute on the merged `[task]` table, so the `_env` and
      `_eval` forms resolve as `_resolved()` in `core.config` does; an unset variable or failing
      command is a `ConfigurationError` naming the form and its source, and the exit-3 refusal
      blames the form given (`from: HYPERSHELL_TASK_OUTPUT_ENV`). The relay reads its destination
      through `configured_destination()`, so it is fixed with it. Tests:
      `test_configured_destination_variants`, `test_output_by_variable_or_command` (both forms, end
      to end through `hs cluster --capture`), `test_configured_spool_keep_variants`,
      `test_relay_output_by_variable_reaches_site_clients`.
- [x] **Review cycle 2 · the 2026-11-29 direction: `--capture -o DEST`, handover by options.** The
      CLI ruling (`AGENTS.md`, `invariants.md` §10/§11) retired the option floor, and the
      maintainer amended R2/R7 and approved the CLI changes in the GOAL Clarifications:
      - `hs client` and `hs cluster`: `-o/--output` given with `--capture` names the destination
        (`core.io.option_destination`: an empty value or one no backend can use is an
        `ArgumentError` naming `-o/--output`, exit 2; a backend's RuntimeError passes as it is).
        The option wins and `task.output` is then not read at all. Without `--capture`, `-o` is
        still the merged stream (`hs cluster`: local mode only); `-e` with `--capture` is still
        refused. With `--capture`, `-o` is allowed in every `hs cluster` mode, and the app's own
        `output_stream` stays <stdout>. `ClientThread`, `run_client` and `LocalCluster` take
        `output=` (used in place of `task.output`, checked with `check_template`).
      - Second maintainer decision (2026-11-29, coordinator): **a destination set by
        `task.output` turns capture on** for `hs client`, `hs cluster` and `hs relay` alike. An
        explicit `-o`/`-e` without `--capture` (the merged streams) wins and leaves capture off
        without error; `--capture -o DEST` wins over the key; unset changes nothing. So a bad
        `task.output` now exits 3 on these commands whenever it applies, not only when capturing.
        With the merged streams and `--monitor`, the key is still read for the metrics file alone.
      - `client_launch()` emits `--capture -o <destination>` when capturing with a destination and
        `--capture` alone without one; `-o` never without `--capture`. The `HYPERSHELL_TASK_OUTPUT`
        handover is gone: no `OUTPUT_ENV`, no launch-env entry, no Open MPI forward entry (back to
        the key alone, `ompi_env_list()`), no `--ssh` export word. The launching clusters pass
        `output` only with `capture`; since a configured destination turns capture on, a launch
        with `--monitor` and a destination is capturing too, and `-o` is never handed without
        `--capture` (where it would mean the merged stream). This removes
        N1's cause: a launched or site client given `-o` never reads `task.output`, so an inherited
        `HYPERSHELL_TASK_OUTPUT_ENV` beside a handed-over variable can no longer make two forms.
      - `core.io._task_setting` keeps cmdkit's own text for the "more than one variant"
        `AttributeError` (it carries no command output) and still names only the type for an
        `_eval` failure.
      - The option floor is retired in the tests: `CONTRACT_TAG`/`CONTRACT_CLIENT_OPTIONS` and the
        tagged-client parse test are replaced by `test_launch_contract_accepted_by_this_client`
        (every emitted option, in every mode, is an exact option string of this release's
        `hs client` parser, and `ClientApp.from_cmdline` + `check_args` read every value back, a
        fractional `-R` and `--capture -o` included). The old-peer refusal test keeps its tag as
        `OLD_PEER_TAG` (a pre-2.9.0a10 framing peer, not a floor). `plain_rate`/`plain_seconds`
        keep their formatting; only the earlier-release wording went.
      - N1 end to end: `HYPERSHELL_TASK_OUTPUT_ENV=CAMPAIGN_OUTPUT`, `CAMPAIGN_OUTPUT=file://…/out/`,
        `hs cluster tasks.in --capture --launcher env -N1 -H 127.0.0.1` → exit 0, every file under
        `out/` (`test_launched_clients_take_the_destination`, also implied and `-o` forms); a relay's
        site clients likewise (`test_relay_output_by_variable_end_to_end`).
- **Verify:** `uv run pytest -v tests/test_io.py tests/test_capture.py tests/test_cluster_launch.py tests/test_config_schema.py tests/test_bounded_table.py tests/test_env_config.py && .agents/factory/bin/temp_site.sh sh "$PWD/spec/task-output-storage/drive/capture_drive.sh" destination`.
- **Touches:** `src/hypershell/core/{config,config_schema}.py`, `src/hypershell/core/io/`,
  `src/hypershell/client.py`, `src/hypershell/cluster/{__init__,launch,local,remote,ssh}.py`,
  `tests/`, `docs/`.

## Phase P3 — s3:// backend
**Satisfies:** R4, R5 · **Depends on:** P2
**Goal:** turso P5's S3 code, moved behind the interface: upload from the spool at task end, record
the URI on success, keep the spool path and the exit status on failure, stream the object back
from any host with credentials ([`research/01`](research/01-turso-s3-extraction.md)).

- [x] `src/hypershell/core/io/s3.py` from `git show 1d619254:src/hypershell/core/s3.py`: same
      timeouts, retries, multipart and `split_s3_uri`; `put` (`join_s3_uri(destination, name)`,
      content type by extension), `open` (`get_object()['Body']` as a readable stream), `exists`
      (`head_object`, 404 → False), `delete`, `check` (`require_s3`, bucket present); one client per
      executor thread (thread-local), never the module-level `boto3.client`.
- [x] Packaging: `s3 = ["boto3>=1.28.0"]`; dev `boto3>=1.28.0`, `moto[s3]>=5`, `flask`,
      `flask-cors`; `uv lock` (needs PyPI); CI install-job extras gain `s3`.
- [x] `task.py`: `S3Error` → one-line `runtime_error`.
- [x] Tests: `tests/test_io_s3.py` (P5's `test_s3.py` recast: `aws_env`, `mock_aws`,
      `ThreadedMotoServer` through `AWS_ENDPOINT_URL`; upload/multipart, failure keeps spool path
      and `exit_status` 0, `hs info --stdout/--stderr/--perf` byte-for-byte from a second
      subprocess, guard without boto3 → `runtime_error` naming the extra).
- [x] Docs: `docs/install.rst` (`s3` extra); `docs/config.rst` S3 subsection (credentials from the
      AWS chain; P5's pitfalls: IMDS, checksums, path-style addressing; bucket policy owns lifecycle).
- *As built:* `S3Destination` keeps one client per thread (`threading.local`) on the registered
  backend; `put` turns boto3's `S3UploadFailedError` and botocore errors into a one-line `S3Error`
  ("Could not store …"), which the executor logs and survives; `open` wraps the `get_object` body
  in a buffered raw stream (read errors are `S3Error` too); `exists` treats a 404 (missing key or
  bucket) as False. Content type by extension (`out`/`err` text, `csv` CSV, else octet-stream).
  `is_s3_uri` accepts any letter case of the scheme, matching `scheme_of`. `S3Error` is mapped
  explicitly beside `SSHException` in `hs info` and `hs run` (it is a `RuntimeError`, so the shared
  mapping already gave the same line). Executor-level S3 tests live in `tests/test_io_s3.py`.
  The spool is kept after a successful upload (retention is P4's keeper; turso P5 deleted it).
- **Verify:** `uv run pytest -v tests/test_io_s3.py tests/test_io.py tests/test_capture.py`.
- **Touches:** `src/hypershell/core/io/s3.py`, `src/hypershell/task.py`, `pyproject.toml`, `uv.lock`,
  `.github/workflows/tests.yml`, `tests/`, `docs/`.

## Phase P4 — Spool keeper
**Satisfies:** R6 · **Depends on:** P2
**Goal:** a client thread deletes a spool file only after its push went elsewhere, was handed to the
server, and its copy exists, under `task.spool_keep` (unset keeps everything) (PLAN D6, D7).

- [x] Config: `[task] 'spool_keep': PARAM_UNSET`; `KEYS['task.spool_keep'] = Kind.INT_OR_NONE`;
      `SETTINGS['task.spool_keep'] = COUNT_OR_NONE`; reference entry `.spool_keep` (same commit).
- [x] `core.io.SpoolKeeper` (`core.thread.Thread`; `stop()` halts its loop before `super().stop()`;
      local queue with `DEFAULT_LOCAL_TIMEOUT`): `pushed(task_id, pairs)`, `recorded(task_ids)`;
      policy: unset → never delete; `0` → delete each recorded pair whose `exists(locator)` is true;
      `N` → keep the newest N recorded, delete older ones under the same check; identity pairs never
      enter it. Drains its queue on stop.
- [x] `client.py`: `put_output` reports successful pushes elsewhere; `ClientCollector.put_remote`
      (and `finalize`) calls `recorded` after a successful hand-over; `ClientThread` starts the keeper
      when capturing and joins it after the collector, before the heartbeat (PLAN §3 deviation).
- [x] Tests: `tests/test_spool_keep.py` (unit policy table; never deletes unrecorded, identity, or
      missing-copy files; integration with a `file://` destination and `spool_keep = 0` and `= 2`;
      default leaves every spool file); `tests/test_bounded_table.py` stays green.
- [x] Drive mode `keep`.
- [x] Docs: `docs/config.rst` retention paragraph (`task.spool_keep`, per client, unset keeps all,
      `0` for `s3://` deployments that want the spool freed).
- *As built (amendment):* the count is of **tasks**, not files: `N` keeps the spool files of the
  newest N recorded tasks (a task's `.out`/`.err`/`.csv` go together), so the meaning does not change
  with `--monitor`. The keeper is built only when the client captures, `task.output` is set **and**
  `task.spool_keep` is set: unset keeps everything without a thread, and with no destination every
  push is the identity, so the spool is the only copy and nothing could be removed. It is a plain
  `core.thread.Thread` loop over one local queue (`pushed`/`recorded` reports, `finish()` sentinel),
  not an FSM; `stop()` sets its halt flag before `super().stop()`, and `ClientThread.stop()` stops it
  after the collector. `exists()` raising (store out of reach) keeps the file with a WARNING, as a
  missing copy does. `configured_spool_keep()` reads the key (checked at load by `SETTINGS`).
  S3 coverage (`keep = 0` empties the spool; a failed upload under `0` keeps it) is in
  `tests/test_io_s3.py`.
- **Verify:** `uv run pytest -v tests/test_spool_keep.py tests/test_io.py tests/test_capture.py tests/test_client.py tests/test_client_return.py tests/test_bounded_table.py && .agents/factory/bin/temp_site.sh sh "$PWD/spec/task-output-storage/drive/capture_drive.sh" keep`.
- **Touches:** `src/hypershell/core/io/__init__.py`, `src/hypershell/core/{config,config_schema}.py`,
  `src/hypershell/client.py`, `tests/`, `docs/`.

## Phase P5 — Relay
**Satisfies:** R7, R2 · **Depends on:** P3
**Goal:** a relay with `task.output` set launches capturing site clients that receive the
destination by configuration, so an upstream `hs info` reads output that ran at a site under
`s3://` (PLAN D8, [`research/03`](research/03-launch-and-relay.md)).

- [x] `relay/site.py`: `zone_launch(..., capture=False, output=None)` → `client_launch`;
      `site_cluster(..., capture=False, output=None)`; `relay/__init__.py`: `RelayThread.__init__`
      threads both to `site_cluster` and every per-zone `zone_launch`; `RelayApp` resolves its
      `task.output` with `check_template` at start and sets `capture=True` when it is set.
- [x] Tests: `tests/test_relay_launch.py` (capture and handover per mode; none without a
      destination; `HYPERSHELL_TASK_OUTPUT` survives `scrub_environment()`, `[task]` survives
      `site_config_copy()`); `tests/test_relay_output.py` (integration: upstream server and relay as
      separate processes, moto server, `task.output = s3://…` at the relay, upstream
      `hs info --stdout` reads the object byte-for-byte).
- [x] Docs: `docs/cli/relay.rst` (site clients capture under a destination; replace the stranded-
      output note, `versionchanged:: 2.10.0`).
- *As built:* `RelayApp.output` (a cached property) is `core.io.configured_destination()`, read in
  `check_args` so a bad template exits 3 before the site is touched; `RelayApp.run` passes
  `capture=self.output is not None` and `output=self.output`. `zone_launch` hands `output` to
  `client_launch` only when `capture` is set, so a destination never reaches a client that does not
  capture. `[task]` (with `spool_keep`) and `HYPERSHELL_TASK_SPOOL_KEEP` crossing the fence are pinned
  beside the destination. `tests/test_relay_output.py` runs the upstream server and relay as separate
  processes (the `test_relay_workload` harness) with a moto server; it also pins that a relay with no
  destination records no output paths. `docs/cli/relay.rst` gains a "Captured output at a site"
  section and the stranded-output bullet is replaced (`versionadded`/`versionchanged:: 2.10.0`).
- [x] **Review cycle 2 · relay options (2026-11-29 direction).** `hs relay` gains `--capture` and
      `-o/--output`: `RelayApp.output` is `option_destination(-o)` with `--capture`, else
      `configured_destination()` (D8 kept: `task.output` alone turns the site clients' capture on);
      `-o` without `--capture` is refused (a relay has no merged stream), exit 2. `RelayApp.run`
      passes `capture=self.capture or self.output is not None`. Site clients get the destination as
      `--capture -o` through `zone_launch` → `client_launch`, never by environment. Tests:
      `test_relay_output_option`, `test_relay_refuses_a_bad_output_option` (unit/CLI), and
      `test_relay_output_by_variable_end_to_end`, `test_relay_output_option_wins`,
      `test_relay_capture_without_destination` (upstream server + relay processes). The relay's
      fence test keeps pinning that `[task]` and its variables cross to the site (site clients still
      read `task.spool_keep` there).
- **Verify:** `uv run pytest -v tests/test_relay_output.py tests/test_relay_launch.py tests/test_relay_fsm.py tests/test_cluster_launch.py`.
- **Touches:** `src/hypershell/relay/{__init__,site}.py`, `tests/`, `docs/cli/relay.rst`.

## Phase P6 — Docs and regression
**Satisfies:** R9 · **Depends on:** P4, P5
**Goal:** the user docs describe the destination key, the schemes, sharding, retention and relays
as one story, marked for 2.10.0, and the build passes with `-W`.

- [x] `docs/config.rst` "Captured Output" complete and cross-linked (schemes table: `file://`,
      `s3://`; sharded layout; the spool; `task.spool_keep`; relays; a 2.9 `hs info` cannot read a
      2.10 `s3://` or sharded row).
- [x] `docs/security.rst` (the `hs info` SFTP fetch now streams with no local copy; S3 credentials
      stay in the AWS chain); `docs/_include/task_run_desc.rst`; `docs/getting_started.rst` pointer
      from `--capture` to the new section; `AGENTS.md` repository map (`core/io`).
- [x] Every new passage carries `versionadded`/`versionchanged:: 2.10.0`; examples follow the
      conventions above.
- *As built:* `docs/config.rst` gains a schemes table (destination and recorded locator per scheme),
  a binary-safe read paragraph (`hs wait` through `hs info`), and "Relays" and "Compatibility"
  subsections; the compatibility note says a client of an earlier release writes flat paths, not
  that a 2.9 client ignores the variable (unconfirmed for every 2.9 alpha, `research/03`).
  `docs/cli/task_run.rst` takes the 2.10.0 marker beside the `task_run_desc.rst` include. The man
  pages in `share/man/` still carry the old `hs run` sentence: they are regenerated at release, not
  per commit. The docs build binds a socket (`sphinx_sitemap`), so it runs outside a sandbox.
- [x] **Review cycle 1 · F3/F4/F5 (docs).** F3: the `.output` reference entry says `file://`
      copies are sharded and S3 keys are `<prefix>/<id>.<ext>`, as `config.rst` does. F4: `AGENTS.md`
      and `.agents/factory/invariants.md` give the client's shutdown order as scheduler → executors
      → collector → spool keeper → heartbeat, the keeper after the collector because it needs the
      collector's last recorded report. F5: `docs/security.rst` no longer advises write-only access
      (clients need `s3:PutObject` and `s3:GetObject`; `HeadObject` needs `s3:GetObject`, and with
      write access alone the keeper keeps every file and warns), and the retention paragraph of
      `config.rst` says so where it recommends `spool_keep = 0` under `s3://`.
- [x] **Review cycle 2 · docs for the 2026-11-29 direction.** Usage and help snippets for
      `hs client`, `hs cluster` and `hs relay` (`[--capture [-o DEST] | [-o PATH] [-e PATH]]`,
      `--capture`'s default "when task.output is set"), the bash and zsh completions (relay gains
      `--capture`, `-o`), `docs/cli/{client,cluster,relay}.rst` (`versionchanged`/`versionadded::
      2.10.0`), `docs/config.rst` Captured Output (implied capture, `--capture -o`, launch hands
      options; the `HYPERSHELL_TASK_OUTPUT` handover text and the S3 example's export are gone),
      `docs/cli/relay.rst` (configuration stays the recommended way; the options for one-off runs),
      `docs/security.rst` (the destination shows in a launched client's argv; it is a location,
      not a credential), `config_param_ref.rst` `.output`, `config_task_env.rst` (flat paths when not
      captured), `getting_started.rst`. Man pages are regenerated at release.
- *As built (review cycle 1):* F5 ruled by the maintainer on 2026-11-29: the keeper keeps its
  existence check before deleting (it fails safe), and the finding is resolved in the docs.
- **Verify:** `uv run --python 3.12 --group docs sphinx-build -W --keep-going -q -E -b html docs docs/_build/html && uv run pytest -v tests/test_io.py tests/test_io_s3.py tests/test_capture.py tests/test_spool_keep.py tests/test_relay_output.py tests/test_cluster_launch.py tests/test_config_schema.py tests/test_bounded_docs.py tests/test_completions.py`.
- **Touches:** `docs/`, `AGENTS.md`.

---

## How `hs-build` drives this

1. `next_phase.py` prints the next actionable phase (statuses are authoritative; the
   `current_phase` pointer is reconciled against them).
2. Pre-flight: clean tree, on `branch`, `base` reachable.
3. Execute every `[ ]` in the phase (consult `PLAN.md` / `research/` for detail).
4. Run the phase's `verify:` command — never advance on a checkbox alone.
5. Amend this file freely if reality diverges (regenerate frontmatter with `set_phase.py`; note the
   amendment in the commit body). STOP and escalate only on a **`GOAL.md` contradiction**.
6. Mark the phase `done`, advance `current_phase`, `--touch`; one `[feature]` commit; stop and report.
