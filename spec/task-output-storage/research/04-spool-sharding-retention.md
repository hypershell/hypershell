# 04 — The spool: sharding, the push point, and retention

*Read-only research for `hs-plan`, 2026-11-27, against e908b7f4.*

## Task ids and sharding (R3)

- Task ids come from `core/uuid.py`: UUIDv7 when the `uuid7` extra (`uuid-utils`) is installed,
  else UUIDv4. **A v7 id starts with a 48-bit millisecond timestamp**, so sharding on the leading
  characters would put a campaign's recent tasks in the same few directories. The **trailing** 12 hex
  digits (the node field) are random in both versions.
- Layout chosen: `<root>/<id[-4:-2]>/<id[-2:]>/<id>.<ext>` — two levels of 256. Every non-leaf
  directory holds at most 256 entries (a hard bound). A leaf holds the `.out`/`.err`/`.csv` of the
  tasks hashed to it: about 3·N/65,536 entries for N tasks, so under ~1,000 entries up to ~20 M tasks
  and ~4,600 at 100 M. That bound is statistical, not a constant (see PLAN open question Q2).
- Cost: a small run creates up to two directories per task (one `mkdir` each on Lustre/GPFS, the same
  metadata class as the file creates it saves the directory from). `os.makedirs(..., exist_ok=True)`
  is race-safe across executors and clients sharing a filesystem.
- Rejected: leading-character shards (v7 clustering), date directories (unbounded per period),
  per-client counters (needs cross-client state; the root would hold one entry per client instance).

## Where the spool and the default destination are

- Today `task_env()` (`client.py:579-581`) names `<lib>/task/<id>.{out,err,csv}` for **every** task
  (the variables exist even without `--capture`), and `start_task()` (`client.py:883-891`) opens them
  only under `--capture`/`--monitor`.
- This cycle: the spool is `<lib>/task/<shard>/<id>.<ext>`; `TASK_OUTPATH`/`TASK_ERRPATH`/
  `TASK_CSVPATH` name the spool (the file the task's descriptors really are). With no destination the
  spool **is** the output (R2's "under `<lib>/task/` as `file://`"): the push is the identity and
  writes nothing.

## The push point

- `wait_task()` process-exit branch (`client.py:907-921`) closes the handles and calls
  `release_resources()` before returning `WAIT_RATE`; it is the only exit-to-`WAIT_RATE` transition
  (stop/term/kill return to `WAIT_TASK`). P5's `PUT_OUTPUT` sits exactly there, so upload time never
  counts in `duration` and never holds cores or memory.
- The executor puts the finished task on `outbound`; `ClientCollector.put_remote()`
  (`client.py:486-499`) hands the bundle to the server's `completed` queue. **Results carry no
  acknowledgement** (the server writes them in `Task.apply_results` with no reply), so the furthest a
  client can know its locator went is "the bundle carrying it was handed over". A stronger "recorded
  in the database" signal needs a wire change, which R8 forbids.

## Retention model (R6)

- The log handler's `keep` (`core/logging.py:326-352`, `logging.file.keep`, `I` + `COUNT_OR_ZERO`)
  leaves the newest *N* uncompressed rotations and deletes older ones **only when compression is on**,
  i.e. only once a compressed full copy exists: the same rule as "never delete the only full copy".
  Compression runs on a plain daemon thread fed by a queue (`background_compression`,
  `core/logging.py:501-512`).
- `relay.min`/`relay.max` use `Kind.INT_OR_NONE` with `COUNT_OR_NONE` (`config_schema.py:113,752,834`):
  `0` is none, `<none>`/unset leaves it unset. That kind gives a retention count whose **unset**
  default means "keep everything" (R6's default) while `0` keeps the log handler's meaning.
- A per-process keeper sees only the spool files its own client pushed. Clients are often short-lived
  (autoscaled, exit on idle), so an **age** policy held in memory would rarely fire before exit, and a
  cross-process sweep of a sharded tree at every client start is a metadata storm on Lustre. A
  **count** policy (`0`: delete each once recorded; `N`: keep the newest N) works per process and
  leaves at most N files per client behind.
- Deleting is a local unlink of the spool file. The check that a full copy exists elsewhere is
  `exists(locator)` on the destination (a `stat` for `file://`, a `HEAD` for `s3://`), done off the
  result path, on the keeper thread.

## Risks

- A leaf's size grows with N (statistical bound; Q2).
- Spool files a client pushed but still holds when it exits stay (count policy, per process): at most
  N per client; with `0`, only those whose bundle was never handed over.
- The keeper thread adds one stage to the client's shutdown chain (after the collector).
