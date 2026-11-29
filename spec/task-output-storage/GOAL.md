# GOAL — Captured output for millions of tasks: one I/O layer, destinations by URL

> **Origin spec.** The *what* and *why* — the locked contract `hs-review` grades against.
> The *how* lives in [`PLAN.md`](PLAN.md) and [`TECH.md`](TECH.md) (written by `hs-plan`).

- **slug:** task-output-storage
- **kind:** feature
- **appetite:** big
- **target:** 2.10.0 (the first 2.10.0 alpha; the first of three output cycles, then
  `task-output-bundles` and `task-output-stored`; `run-srun-semantics` builds on this one)

## Problem

HyperShell schedules millions of tasks over long campaigns, but captured output has no design to
match. Mapped on `develop` a093341e (2026-11-26), re-confirmed on 385ca06d (2026-11-27; only #130
touched these paths since, in display code):

- **One flat directory, kept forever.** Under `--capture`, `task_env()` (`client.py:559`) points
  `<lib>/task/<id>.out`, `.err` and `.csv` into one directory per site, with no sharding.
  `TaskExecutor.start_task()` (`client.py:867`) hands the files to `Popen`, and nothing ever removes
  them. Millions of small files in one directory is bad form on any filesystem, and worse on Lustre
  and GPFS.
- **Retrieval ignores the path stored on the row.** `outpath`/`errpath`/`csvpath` hold an absolute
  path on the client host. `hs info --stdout` recomputes the path from the reader's own site, and
  only when that file is missing does it SFTP the files from `client_host` (paramiko, no timeout),
  keeping the copies in the reader's `lib/task/` for good. Reads are in text mode, so binary output
  fails.
- **Relays strand output.** A relay's site clients never capture, and `hs relay` has no
  `--capture`. A result carries site-node paths upstream as they are.
- **Capture is a command-line flag only.** `--capture` has no configuration key, and the launch
  contract forbids new options on launched clients, so a destination must arrive by configuration.
- **S3 is already built on a branch that will not merge soon.** `feature/turso` P5 (1d619254) added
  `core/s3.py`, `task.capture`, `TaskState.PUT_OUTPUT` and an `[s3]` extra: it spools locally,
  uploads at task end, records the `s3://` URI, and `hs info` reads it back. It is tied to Turso only
  by packaging; Turso itself is paused (maintainer ruling, 2026-11-11).

## Outcome / vision

A deployment chooses where captured output lands, by configuration. Every command that shows output
finds it from the task row alone, wherever the task ran.

- **One module, `core.io`,** with one interface: put a spooled file at a destination and get back a
  locator; open a locator for reading. Schemes register behind it, so `TaskExecutor` does not grow a
  branch per backend. This cycle brings `file://` (today's paths, sharded) and `s3://` (turso P5,
  extracted). `tar://` and `stored://` follow in their own cycles.
- **The task always spools locally,** as today. A client-side push moves each finished task's files
  to the destination and records the locator on the row. A retention policy cleans up the spool.
- **Retrieval goes through `core.io`.** `hs info`, `hs run` and `hs wait` read the locator from the
  row, open it through `core.io`, and stream the bytes unchanged. SFTP becomes one transport behind
  `file://` on another host, not the retrieval design.

## Acceptance criteria (the contract)

- **R1** — `core.io` SHALL define a destination interface (put, open, exists, delete) and a scheme
  registry, and `TaskExecutor` SHALL reach output storage only through it.
- **R2** — The destination SHALL be set by configuration (a URL template key) or by `-o/--output`
  given with `--capture` on `hs client`, `hs cluster` and `hs relay`, the option winning. A command
  that launches clients SHALL hand them the destination as `--capture -o <destination>`, so a client
  too old to take it fails at launch. A destination set by configuration SHALL turn capture on, unless
  the command line asks for the merged stream (`-o` or `-e` without `--capture`). With no destination
  configured it SHALL default to today's behaviour: with capture off nothing is written; with
  `--capture` and no destination set, output lands under `<lib>/task/` as `file://`.
  *(Amended by the maintainer, 2026-11-29: it read "SHALL reach launched clients and relay site
  clients through configuration rather than new options".)*
- **R3** — `file://` SHALL shard its directory so that no directory holds more than a bounded number
  of entries, and retrieval SHALL still read the flat paths written before 2.10.
- **R4** — WHEN a task finishes under `s3://`, the client SHALL upload from the spool, record the URI
  on success, and IF the upload fails THEN keep the spool path on the row and leave `exit_status`
  untouched.
- **R5** — `hs info --stdout/--stderr/--perf`, `hs run` and `hs wait` SHALL read output from the
  row's locator, for every registered scheme, binary-safe (bytes unchanged), from any host that can
  reach the destination. A bare path SHALL read as `file://` (local, else from `client_host` over
  SFTP, as today).
- **R6** — A client SHALL delete a spooled file only after its push is recorded, and SHALL never
  delete the only full copy. Under `file://` the spool retention SHALL follow an age or count policy
  set by configuration, like the log handler's `keep`. The default SHALL keep everything, as today.
- **R7** — A relay SHALL take its destination from `--capture -o` or from configuration and SHALL
  pass it to its site clients as options, so an upstream `hs info` reaches output that ran at a site
  under `s3://`. *(Amended by the maintainer, 2026-11-29: it read "by configuration".)*
- **R8** — The locator SHALL live in the existing `outpath`/`errpath`/`csvpath` columns; there SHALL
  be no schema change and no change to the queue's wire format, and a 2.9 peer's rows SHALL read
  unchanged.
- **R9** — The user docs SHALL describe the destination key, the schemes, sharding, retention and
  relays, under `versionadded`/`versionchanged:: 2.10.0` markers.

## Non-goals (no-gos)

- `tar://` bundles (`task-output-bundles`) and `stored://` in-database output (`task-output-stored`).
- `hs run` behaving like `srun` (`run-srun-semantics`), beyond reading output through `core.io`.
- The merged `-o` output stream and its interleaving (`output-interleaving-line-atomic`).
- Hardening the SFTP transport itself (host keys, timeouts) and `ENOSPC`/stdin hygiene
  (`client-io-hygiene`), beyond routing it behind `file://`.
- Moving or re-sharding output files written before 2.10 (they are read where they are).
- fsspec or any general filesystem abstraction; schemes are our own small backends.
- Turso and its R13–R15 (dropped there when that cycle resumes).

## Clarifications

- **Q:** fsspec, or our own backends? — **A:** Our own small backends behind the one `core.io`
  interface: boto3 loaded lazily for s3, paramiko for sftp, plain files locally (maintainer,
  2026-11-26).
- **Q:** What about S3 from `feature/turso` P5? — **A:** Extract it into `core.io` as the `s3://`
  backend. Turso's GOAL drops R13–R15 when that cycle is next picked up (maintainer, 2026-11-26).
- **Q:** Where does the locator live? — **A:** In the existing `outpath`/`errpath`/`csvpath` TEXT
  columns, as a URL. A bare path reads as `file://`. No schema or wire change (maintainer,
  2026-11-26).
- **Q:** How is the spool cleaned up? — **A:** By a client thread with a `keep`-style policy,
  modelled on the log handler's rotation thread. It never deletes the only full copy. The default
  keeps everything (maintainer, 2026-11-26).
- **Q:** Are relays in scope? — **A:** Yes, by configuration: the relay passes the destination to its
  site clients (maintainer, 2026-11-26).
- **Q:** How is the work cut? — **A:** Three cycles, each in its own 2.10.0 alpha: this one, then
  `task-output-bundles`, then `task-output-stored` (maintainer, 2026-11-26).
- **Q:** Which comes first, this or `run-srun-semantics`? — **A:** This one; `hs run` builds on its
  retrieval (maintainer, 2026-11-26).
- **Q:** Who accepts this GOAL into a cycle? — **A:** The foreman, under the maintainer's go to run
  the 2.10.0 output series then srun, with GOAL sign-off delegated (maintainer, 2026-11-27). R8 and
  R9 were added at acceptance to state the seed's constraints (no schema or wire change) and the
  docs requirement as gradeable lines.
- **Q:** Does R5 require `hs wait` to print captured output? — **A:** No. `hs wait` shows a task
  through `hs info`, so it reads output through `core.io` that way; printing output from `hs wait`
  is a new option and belongs to `run-srun-semantics` (foreman, 2026-11-27, at plan).
- **Q:** What does "bounded" mean in R3? — **A:** Two levels of 256 shards on the task id's trailing
  hex: every directory above the leaves holds at most 256 entries, and a leaf's count is
  statistical, under about 1,000 up to about 20M tasks. A hard per-leaf bound would need state
  shared across clients (foreman, 2026-11-27, at plan).
- **Q:** R6 says "age or count"; is count alone enough? — **A:** Yes: a count policy meets R6. An
  in-memory age limit rarely fires before a short-lived client exits (foreman, 2026-11-27, at plan).
- **Q:** Under `s3://`, is the spool kept by default? — **A:** Yes, per R6's default; a keep of 0
  restores turso P5's delete-after-upload (foreman, 2026-11-27, at plan).
- **Q:** Where does the push run? — **A:** In the executor, as a `PUT_OUTPUT` state after the task's
  resources are released (turso P5's placement), not a separate pusher thread; revisit if uploads
  measurably cost throughput (foreman, 2026-11-27, at plan, PLAN D1).
- **Q:** How does the destination reach launched clients? — **A:** As options,
  `--capture -o <destination>`. The launch contract that allowed launched clients no new options is
  retired by the CLI ruling (`AGENTS.md`, working rules): a client too old for an option fails at
  launch rather than silently dropping what was asked. A launch no longer hands over
  `HYPERSHELL_TASK_OUTPUT` (maintainer, 2026-11-29, at review cycle 2).
- **Q:** Which CLI changes are approved for this cycle? — **A:** `-o/--output` given with `--capture`
  names the destination on `hs client` and `hs cluster` (every mode); today the pair is refused.
  Without `--capture`, `-o` stays the merged output stream; `-e` with `--capture` stays refused.
  `hs relay` gains `--capture` and `-o/--output` with the same meaning; it has no merged stream, so
  its `-o` needs `--capture` (maintainer, 2026-11-29). The wider audit of `hs relay`'s options is the
  `relay-cli-parity` seed.
- **Q:** Does a destination in configuration turn capture on? — **A:** Yes, on `hs client`,
  `hs cluster` and `hs relay` alike, with no `--capture` needed, so a deployment can be described by
  configuration alone, which the guides recommend. The command line still wins: `--capture -o` names
  another destination, and `-o` or `-e` without `--capture` is the merged stream with capture off. A
  bad configured destination exits 3 wherever it applies (maintainer, 2026-11-29; it extends plan D8,
  which applied to relays only).
- **Q:** With capture off, where do `TASK_OUTPATH`, `TASK_ERRPATH` and `TASK_CSVPATH` point? —
  **A:** At the flat pre-2.10 paths under `<lib>/task/`, as on 2.9, so a task that writes them itself
  still works and nothing new is written; only captured files are sharded (maintainer, 2026-11-29,
  review cycle 2, N2).

## Related materials

- Seed: `issues/task-output-storage.md`
- `feature/turso` P5 (1d619254): `core/s3.py`, `task.capture`, `TaskState.PUT_OUTPUT`;
  `spec/turso/research/03-s3-output.md` on that branch
- `src/hypershell/client.py` (`task_env`, `TaskExecutor.start_task`), `src/hypershell/task.py`
  (`hs info --stdout`), `src/hypershell/core/remote.py`, `src/hypershell/relay/site.py`,
  `src/hypershell/core/logging.py` (rotation, `keep`), `data/model.py` (`outpath`, `revert_columns`)
- Related seeds: `client-server-version-alignment`, `relay-cli-parity`, `client-io-hygiene`, `output-interleaving-line-atomic`, `task-output-bundles`,
  `task-output-stored`, `run-srun-semantics`
