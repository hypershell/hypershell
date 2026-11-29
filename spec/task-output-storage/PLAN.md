# PLAN — Captured output for millions of tasks: one I/O layer, destinations by URL

> **Status:** Draft for review · **Last updated:** 2026-11-27
> **Authoritative technical design.** The *how*. Vision/contract is [`GOAL.md`](GOAL.md);
> the phased executable roadmap is [`TECH.md`](TECH.md). Backing detail is in
> [`research/`](research/). Every design element traces to a GOAL R-ID.

## 1. Summary

A new package, `hypershell.core.io`, owns captured output: a small destination interface
(`put`, `open`, `exists`, `delete`), a scheme registry with `file` and `s3` backends, the sharded
local spool, and the spool keeper. The client keeps spooling every task's files locally, as today,
now under `<lib>/task/<xx>/<yy>/`; after the process exits, one new executor state pushes the files
to the destination named by the `task.output` URL template and records the returned locator in
`outpath`/`errpath`/`csvpath`. `hs info`, `hs run` (and `hs wait`, through `hs info`) open the row's
locator through `core.io` and stream bytes unchanged. The S3 backend is turso P5 extracted; relays
turn capture on for their site clients when a destination is configured. No column, no wire format
and no client option changes. Six phases, inside a big appetite.

## 2. Design

### 2.1 Decisions (planner's calls, 2026-11-27; foreman may overrule)

Each was a "stop for a human" point in `hs-plan`; under the delegated sign-off the planner made the
call. Summary table in [`research/00-digest.md`](research/00-digest.md).

- **D1 — Push in the executor, not a pusher thread.** A new `TaskState.PUT_OUTPUT` (next free
  value, `actions` entry) is entered from `wait_task`'s process-exit branch, after the handles close
  and `release_resources()`, and always returns `WAIT_RATE`. *Rejected:* a pusher thread between the
  executors and the collector (the seed's suggestion) — it adds an FSM and a stage in the middle of
  the load-bearing client shutdown chain (§6) in a file with no dedicated tests, to save an executor
  thread (not cores or memory) for a bounded time; the default `file://` push is the identity and
  costs nothing. A pusher can follow if measurements show slot starvation under `s3://`.
- **D2 — Keys `task.output` and `task.spool_keep`.** `task.output`: text, a URL template, unset by
  default. `task.spool_keep`: `Kind.INT_OR_NONE` with `COUNT_OR_NONE`, unset by default.
  *Rejected:* `task.capture` (turso's unreleased name; reads as the `--capture` switch),
  `task.destination`, a new `[output]` table for two keys, and anything under `[relay]` (fenced from
  site clients, `research/03`).
- **D3 — `file://` locators are bare absolute paths on the row.** The bare path is the canonical
  `file://` form (GOAL clarification: "a bare path reads as `file://`"), so rows look like 2.9 rows,
  `TASK_OUTPATH` equals the row value under the default, and no percent-encoding is needed.
  `file:///path` and `file://localhost/path` are accepted on read and as a destination;
  `file://host/path` is read over SFTP from that host. *Rejected:* writing `file://` URLs (encoding
  hazards for template-built paths; every `hs list` row changes shape for no reader's gain).
- **D4 — Shard on the trailing hex.** `<root>/<id[-4:-2]>/<id[-2:]>/<id>.<ext>`. *Rejected:*
  leading characters (UUIDv7 ids start with a timestamp, so recent tasks would cluster), date
  directories, per-client counters (`research/04`).
- **D5 — The spool is `<lib>/task/` sharded; with no destination it is the output.** The push is the
  identity and the row records the spool path.
- **D6 — One retention count for every scheme; unset keeps everything.** `task.spool_keep` unset:
  nothing is deleted (R6's default, and "as today" for every scheme). `0`: a spool file is deleted
  once its push is recorded. `N`: the newest N recorded spool files a client holds are kept, older
  ones deleted. A spool file is deleted only when (a) its push went to a location other than itself,
  (b) the push is recorded (D7), and (c) `exists(locator)` is true at that moment. The count is per
  client process; files a client still holds at exit stay. *Rejected:* an age policy (short-lived
  clients exit before an in-memory age fires; a cross-process sweep of a sharded tree at each client
  start is a metadata storm), and turso's delete-right-after-upload for `s3://` (a second, scheme-
  dependent default; `task.spool_keep = 0` gives that behaviour). R6 reads "an age **or** count
  policy"; this plan delivers count (open question Q3).
- **D7 — "Recorded" means the bundle carrying the locator was handed to the server.** The collector
  tells the keeper after `put_remote()` succeeds. Results carry no acknowledgement, and a stronger
  signal needs a wire change (R8 forbids). If a client dies between upload and hand-over, the spool is
  kept (never deleted) and the task is recovered as an orphan, as today.
- **D8 — A relay captures when its `task.output` is set.** `RelayApp` passes `capture=True` (and the
  destination, D9) to `site_cluster`/`zone_launch`; `--capture` is already in the 2.9.0a4 option
  floor. With no destination, site clients do not capture (today). *Rejected:* a new boolean key (one
  more key for a case the destination already implies) and `hs relay --capture` (CLI surface the seed
  did not ask for). Flagged for the foreman.
- **D9 — `client_launch(output=…)` hands the destination over by environment.** When a cluster
  captures and `task.output` is set, the launch env gets `HYPERSHELL_TASK_OUTPUT` (launcher modes),
  the Open MPI forward list names it (or a `-x` beside the user's), and `--ssh` gets one
  `HYPERSHELL_TASK_OUTPUT=…` export word whatever `--env` says. The `HYPERSHELL_SERVER_AUTH`
  precedent; `ClusterApp`/`RelayApp` read the key, constructors take `output=` (§11).
- **D10 — Per-task template; refuse bad templates at start.** The template expands in
  `create_task` after the resource check against the args with `{id, attempt, group, client_host,
  slot, slot_count}` (P5). A failed expansion, or a result with no registered scheme, logs ERROR and
  keeps that task's output in the spool (never `TASK_TEMPLATE_ERROR`). At start
  (`ClientThread.__init__`, `ClusterApp.check_arguments`, `RelayApp`), a raw template that does not
  begin with a registered scheme or `/` exits 3 (`ConfigurationError`, naming the source by `blame`);
  `s3://` without boto3 exits `runtime_error` naming the `s3` extra. Checked only when the command
  captures (`--capture` or `--monitor`).
- **D11 — `file://` put copies through a temporary name.** Target `<dest>/<shard>/<id>.<ext>`,
  parents made with `exist_ok`, written as `<target>.part-<pid>` then `os.replace` (no reader ever
  sees a partial file). Identity when the target resolves to the spool path.
- **D12 — Bare-path read order.** The path on this host → the reader's own flat
  `<lib>/task/<id>.<ext>` (where 2.9 kept SFTP copies and same-host-other-site output) → when
  `client_host != HOSTNAME`, stream from `client_host` over SFTP with no copy kept.
- **D13 — `core/io/` is a package** (`__init__.py`, `file.py`, `s3.py`), so each backend's
  dependency stays in its own module and boto3 is imported only on use.

### 2.2 `hypershell.core.io` (R1)

`src/hypershell/core/io/__init__.py`:

- `class Destination(ABC)`: `put(path: str, destination: str, name: str) -> str` (store the local
  file `path` as `name` under the expanded `destination`; return the locator), `open(locator: str,
  host: Optional[str] = None) -> BinaryIO` (a readable binary stream; `host` is the row's
  `client_host`, used only by `file`), `exists(locator: str) -> bool`, `delete(locator: str) -> None`,
  and `check(template: str) -> None` (start-time refusal: dependency, malformed root).
- Registry: `register(scheme, backend)`, `scheme_of(value)` (a value starting with `/` is `file`;
  else the text before `://`), `backend_for(value)` (unknown scheme → `UnknownScheme`, a
  `RuntimeError` with a one-line message). `file` and `s3` register at import; `s3` imports boto3
  lazily.
- Module functions the rest of the code calls: `put`, `open`, `exists`, `delete`, `check_template`.
- Spool: `spool_path(task_id, ext, root=None) -> str` (pure, sharded, D4) and
  `open_spool(path) -> IO` (makes parents, opens for text write as today).
- Keeper (`SpoolKeeper`, a `core.thread.Thread`, D6/D7): `pushed(task_id, [(spool, locator)])` from
  the executor, `recorded([task_id])` from the collector, a local queue read with a finite timeout,
  policy from `task.spool_keep`. Started and stopped by `ClientThread` only when capture is on.

`core/io/file.py`: `FileDestination` (`put` D11; `open` D12 via `core.remote.SSHConnection`
with `sftp.open(path, 'rb')`; `exists` = `os.path.exists`; `delete` = `os.remove`, missing ignored).
`core/io/s3.py`: P5's `core/s3.py` moved and recast (`open` wraps `get_object()['Body']`, `exists` =
`head_object` with 404 → False, `delete` = `delete_object`), same timeouts, retries, multipart and
`split_s3_uri` rule (`research/01`).

### 2.3 Client (`src/hypershell/client.py`) (R1, R2, R4, R6)

- `task_env()` names the sharded spool paths through `core.io.spool_path` (D5).
- `TaskExecutor.__init__` takes `destination: Optional[str]` (the raw template); `create_task`
  expands it (D10); `start_task` opens spool files through `core.io.open_spool` and records the spool
  paths on the task (as today); `wait_task` exit branch → `PUT_OUTPUT` when an expanded destination
  is set, else `WAIT_RATE`.
- `put_output()`: for `outpath`, `errpath`, `csvpath` with a spool path, `core.io.put(spool,
  destination, f'{id}.{ext}')`; on success set the column to the locator; on any exception log ERROR
  (task, destination, cause) and keep the spool path. `exit_status` is never touched (R4, §2).
  Successful pushes to another location go to `keeper.pushed`.
- `ClientCollector.put_remote()`: after a successful `completed.put`, `keeper.recorded(ids)` when a
  keeper exists (also on the `finalize` path).
- `ClientThread.__init__`: `destination = core.io.check_template(config.task.output)` when
  capturing; builds the keeper when capturing; shutdown order scheduler → executors → collector →
  **keeper** → heartbeat (§6 deviation row).
- No change to `ClientApp`'s options or help (`--capture`/`--monitor` remain the switches).

### 2.4 Configuration (R2, R6)

- `core/config.py` `[task]` defaults: `'output': PARAM_UNSET`, `'spool_keep': PARAM_UNSET`.
- `core/config_schema.py`: `KEYS['task.output'] = T`, `KEYS['task.spool_keep'] = Kind.INT_OR_NONE`;
  `EMPTY_UNSET` gains `task.output`; `SETTINGS['task.spool_keep'] = COUNT_OR_NONE`.
- `docs/_include/config_param_ref.rst` `[task]`: `.output` and `.spool_keep` entries with
  `versionadded:: 2.10.0`, in the same commit as the `KEYS` entries (§10).

### 2.5 Launch and relay (R2, R7)

- `cluster/launch.py` `client_launch(..., output: Optional[str] = None)` (D9). `RemoteCluster`,
  `AutoScalingCluster`, `SSHCluster`, `LocalCluster` (in-process clients read config directly) take
  `output=`; `ClusterApp` reads `config.task.output` once in `check_arguments` and passes it when
  capturing. Tests pinning `launch.env` exactly unset `HYPERSHELL_TASK_OUTPUT`.
- `relay/site.py` `zone_launch(..., capture=False, output=None)`, `site_cluster(..., capture=False,
  output=None)`; `relay/__init__.py` `RelayThread.__init__(..., capture=False, output=None)` threads
  them to `site_cluster` and every per-zone `zone_launch`; `RelayApp` sets both from its own
  `task.output` (D8). The fence is unchanged: `HYPERSHELL_TASK_*` already survives `is_fenced()` and
  `[task]` survives `site_config_copy()` (`research/03`); a test pins both.
- Site results already carry `outpath`/`errpath`/`csvpath` upstream (`Task.result_columns`), so an
  `s3://` locator written at a site is readable from the hub.

### 2.6 Retrieval (`src/hypershell/task.py`) (R3, R5)

- `TaskInfoApp.print_file(column)`: null locator → today's error; else
  `with core.io.open(locator, host=self.task.client_host) as data:` copy chunks to
  `stream.buffer` (flush the text layer first); a stream with no `buffer` gets the bytes decoded with
  `errors='replace'` (P5). `remote_files`, `copy_remote_files` and the recomputed `outpath`/`errpath`/
  `csvpath` properties go; the flat fallback lives in `FileDestination.open` (D12).
- `hs run` and `hs wait` keep calling `TaskInfoApp`; nothing of theirs reads files directly.
- Exceptions: `UnknownScheme`, `S3Error`, `FileNotFoundError` and paramiko's `SSHException` map to
  one-line errors with `runtime_error`.

### 2.7 Packaging and docs (R4, R9)

- `pyproject.toml`: `s3 = ["boto3>=1.28.0"]`; dev group `boto3>=1.28.0`, `moto[s3]>=5`, `flask`,
  `flask-cors`; `uv.lock`; the CI install job's extras gain `s3` (`.github/workflows/tests.yml`).
- Docs (each phase updates its own pages, §12; P6 completes and cross-links): `docs/config.rst` new
  "Captured Output" section (the key, schemes, template fields, sharding, the spool and
  `task.spool_keep`, relays, S3 credentials and S3-compatible pitfalls from P5);
  `docs/_include/config_param_ref.rst`; `docs/_include/config_task_env.rst` (`TASK_OUTPATH` is the
  sharded spool); `docs/cli/relay.rst` (site clients capture under a destination; replace the
  stranded-output note); `docs/cli/task_info.rst`/`_include/task_info_desc.rst`,
  `_include/task_run_desc.rst` (read from the row, binary-safe, SFTP fallback);
  `docs/security.rst` (SFTP fetch now streams, no local copy; S3 credentials); `docs/install.rst`
  (`s3` extra). Markers `versionadded`/`versionchanged:: 2.10.0`. Examples use top-level commands
  only, never pass a key on the command line, and name no site.

### Requirement → design map

| R-ID | Design element(s) that satisfy it |
|------|-----------------------------------|
| R1 | `core/io/` interface + registry (§2.2); `TaskExecutor` reaches output only through `core.io` (`spool_path`, `open_spool`, `put`) (§2.3) |
| R2 | `task.output` key (§2.4); default identity push (D5); `--capture`/`--monitor` still the switch; `client_launch(output=)` env/forward/export (D9); relay threading (§2.5) |
| R3 | Shard layout (D4) in `spool_path` and `FileDestination.put`; flat 2.9 paths read as bare paths with the reader's flat fallback (D12) |
| R4 | `PUT_OUTPUT` → `core.io.put` to `s3://`; locator on success; spool path kept and `exit_status` untouched on failure (§2.3); `core/io/s3.py` (§2.2) |
| R5 | `print_file` → `core.io.open` for every scheme, binary (§2.6); bare path = `file://` with SFTP from `client_host` (D12); `hs run`/`hs wait` through `TaskInfoApp` |
| R6 | `SpoolKeeper`: deletes only pushed-elsewhere, recorded, `exists()`-confirmed spool files; `task.spool_keep` count, unset keeps all (D6, D7) |
| R7 | `RelayApp` → `RelayThread` → `site_cluster`/`zone_launch` with `capture` and `output`; fence pinned (D8, §2.5) |
| R8 | Locators in the existing TEXT columns; no model, upgrade, codec or `result_columns` change; bare-path rows read unchanged (D3, D12) |
| R9 | Docs set in §2.7 with `versionadded`/`versionchanged:: 2.10.0`; `-W` build |

## 3. Invariant gate (AGENTS.md constitution check)

Checked against [`.agents/factory/invariants.md`](../../.agents/factory/invariants.md) before
research (sections 2, 5, 6, 7, 9, 10, 11, 12 named as touched; §1/§3 read-only through
`result_columns`) and again against this design.

- **§1/§3 Task lifecycle, retry model** — untouched: the client sets result columns it already sets;
  `Task.result_columns` already carries `outpath`/`errpath`/`csvpath`; no new query, column or write
  path. `revert_columns` still omits `csvpath` (pre-existing, out of scope).
- **§2 `exit_status`** — a failed push or expansion never changes `exit_status` and no sentinel is
  added; a template failure on the destination is never `TASK_TEMPLATE_ERROR`.
- **§5 FSM** — `PUT_OUTPUT` has an `actions` entry and returns a state; the keeper is a `Thread` whose
  `stop()` halts its loop before `super().stop()`, and its queue reads use `DEFAULT_LOCAL_TIMEOUT`;
  every S3 call is bounded (connect 10 s, read 60 s, 3 attempts).
- **§6 Shutdown ordering** — executors still drain before the collector; the keeper is appended after
  the collector and before the heartbeat (deviation row). No remote payload changes.
- **§7 Resource accounting** — `PUT_OUTPUT` runs after `release_resources()` and never releases again;
  early-exit tasks (template/resource error) never reach it.
- **§9 Queue transport** — no change to the codec, the exposed methods or the payload shape (R8).
- **§10 Configuration** — both keys in `KEYS`, `task.spool_keep` in `SETTINGS`, `task.output` in
  `EMPTY_UNSET`, reference entries in the same commit; read from the import-time singleton.
- **§11 Cluster orchestration** — no new client option (option floor test unchanged); the destination
  travels in the launch environment like the key; relay site clients still launch only through
  `client_launch()` behind `fence_site`; constructors take `output=`, only `ClusterApp`/`RelayApp`
  read the key.
- **§12 Conventions** — docs and help in the same commit as each change, `versionadded:: 2.10.0`;
  new tests marked `unit`/`integration`; the `s3` extra adds an optional dependency at P5's verified
  floor, no core floor raised; `share/` unchanged (keys complete from `KEYS`).

### Deviation justifications

| Deviation | Why needed | Simpler alternative rejected because |
|-----------|-----------|--------------------------------------|
| Client shutdown chain gains a stage: scheduler → executors → collector → **keeper** → heartbeat (§6) | R6 and the GOAL clarification ask for a client thread that deletes only after the push is recorded, which the collector learns | Deleting inline in the collector puts an `exists()` round trip (an S3 `HEAD`) on the result path; deleting in the executor right after upload deletes before the push is recorded |
| `client_launch()` adds a non-key `HYPERSHELL_*` variable to the launch env, the Open MPI forward list and the ssh exports (§11) | R2: the destination must reach launched clients in every mode by configuration, and `--ssh` without `--env` carries no environment | Relying on shared config files alone leaves an env-set destination unseen by ssh clients and Open MPI ranks |

## 4. Rabbit holes (resolved)

- Turso P5 is mergeable as a backend, not as a branch → move `core/s3.py` into `core/io/s3.py`, keep
  its bounds, fixtures and docs pitfalls ([`research/01`](research/01-turso-s3-extraction.md)).
- Retrieval ignores the row and text-decodes → one `core.io.open` path, bytes to `stdout.buffer`,
  SFTP streamed ([`research/02`](research/02-retrieval.md)).
- Destination by configuration under the launch contract and the relay fence → environment handover
  like the key; `[task]` crosses the fence already; capture is the only missing switch
  ([`research/03`](research/03-launch-and-relay.md)).
- UUIDv7 ids defeat prefix sharding; retention needs a "recorded" signal the wire does not carry →
  trailing-hex shards; collector hand-over as the record ([`research/04`](research/04-spool-sharding-retention.md)).

## 5. Risks & open questions

- **Q1 (R5, `hs wait`)** — `hs wait` prints no captured output today and the GOAL adds no option for
  it. This plan reads R5 as satisfied for `hs wait` because everything it shows goes through
  `TaskInfoApp` → `core.io`. If the maintainer meant `hs wait` to print output, that is a new option
  (scope for `run-srun-semantics`, not this cycle).
- **Q2 (R3, "bounded")** — trailing-hex sharding bounds every non-leaf directory at 256 entries, and a
  leaf at about 3·N/65,536 entries (under ~1,000 to ~20 M tasks): bounded per design scale, not by a
  constant independent of N. A hard constant needs cross-client state (rejected, `research/04`).
- **Q3 (R6, "age or count")** — count only (D6). An age form is a follow-up if long-lived clients
  want it.
- **Q4 (D6 default under `s3://`)** — with `task.spool_keep` unset, the spool keeps every file under
  `s3://` too. Turso P5 deleted after upload; the docs tell `s3://` users to set `0`. The foreman may
  prefer a scheme-dependent default; it would change one line and the docs.
- **Q5 (D8)** — destination implies capture at a relay.
- Upload holds an executor thread, bounded by the S3 timeouts; shutdown can lengthen by that much
  per executor.
- A 2.9 `hs info` cannot read a 2.10 `s3://` or sharded row (R8 promises only the converse);
  documented.
- `HYPERSHELL_TASK_OUTPUT` appears in task environments (as other `HYPERSHELL_*` variables do) and,
  under `--ssh`, on the local ssh command line (a URL, never a credential).
- `AWS_*` credentials reach launcher and site clients by inheritance but not ssh clients or Open MPI
  remote ranks; documented, not solved by this key.
- `uv lock` for the `s3` extra needs PyPI; P3 runs it where the network allows.
- SFTP still has no timeout and auto-adds host keys (non-goal: `client-io-hygiene`).

## 6. Verification strategy

- **Unit** (`tests/test_io.py`): registry and scheme parsing (bare path, `file://`, `localhost`,
  unknown scheme), `spool_path` layout and bounds, `FileDestination.put` (copy, identity, atomic
  replace), `open` order (path, flat fallback, SFTP stubbed), `exists`/`delete`, `check_template`
  refusals; keeper policy (unset, 0, N; never deletes unrecorded, identity or missing-copy files).
  `tests/test_io_s3.py`: P5's moto unit tests recast for the interface, `exists`/`delete`.
- **Integration** (`tests/test_capture.py`): `hsx --capture` in a temp site, then `hs info --stdout`,
  `--stderr`, `--perf` and `hs run`, with output bytes that are not UTF-8 (`printf '\377\000'`),
  checked byte-for-byte; a hand-written 2.9 row with a flat path reads; a row on another host goes to
  SFTP (stubbed); `task.output = file://…` lands sharded copies; `s3://` through a `ThreadedMotoServer`
  in subprocesses (`AWS_ENDPOINT_URL`), including the failed-upload path (missing bucket → spool path
  kept, exit status 0). `tests/test_relay_output.py`: upstream server and relay as separate
  processes, `task.output = s3://…` at the relay, site clients capture, `hs info --stdout` upstream
  reads the object.
- **Contract tests kept green**: `tests/test_cluster_launch.py` (option floor, env pins),
  `tests/test_relay_launch.py`, `tests/test_config_schema.py`, `tests/test_bounded_table.py`.
- **CLI drive**: `spec/task-output-storage/drive/capture_drive.sh` (written in P1, extended in P2/P4)
  under `.agents/factory/bin/temp_site.sh`: capture 300 tasks, list the spool's directory fan-out,
  `hs info --stdout` a binary task, then a `file://` destination and `task.spool_keep = 0`.
- **Docs**: `uv run --python 3.12 --group docs sphinx-build -W --keep-going -q -E -b html docs docs/_build/html`.

---

*Backing research: [`research/00-digest.md`](research/00-digest.md).*
