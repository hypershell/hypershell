# 02 — Retrieval: `hs info`, `hs run`, `hs wait` and the SFTP path

*Read-only research for `hs-plan`, 2026-11-27, against `feature/task-output-storage` at e908b7f4
(= `develop` 1fc48a3f plus the GOAL).*

## Today

- **`TaskInfoApp.print_file`** (`task.py:259-267`) takes `(row path, local path, stream)` from
  `remote_files` (`task.py:277-284`). The *local* path is recomputed from the reader's own site:
  `os.path.join(default_path.lib, 'task', f'{id}.out|.err|.csv')` (`task.py:299-312`). The row's path
  is used only as the SFTP source: when the recomputed file is missing **and** `client_host !=
  HOSTNAME`, `copy_remote_files` (`task.py:286-292`) opens one `SSHConnection(client_host)` and
  `sftp.get`s **all three** non-null row paths into the reader's `lib/task/`, where they stay for
  good. Then `open(local_path, mode='r')` and `copyfileobj` to `sys.stdout`/`sys.stderr` — text mode,
  so non-UTF-8 output raises `UnicodeDecodeError` (or is mangled by newline translation).
- A row whose client ran on this host but under another site (`HYPERSHELL_SITE` differs) is never
  found: the recomputed path is wrong and SFTP is skipped because the host matches.
- A null row path raises `RuntimeError('"outpath" unavailable …')`, which the shared mapping turns
  into a one-line error and a non-zero exit.
- **`hs run`** (`TaskRunApp.run`, `task.py:448-467`) submits, waits (`TaskWaitApp`), then runs
  `TaskInfoApp(print_stdout=True)` and `TaskInfoApp(print_stderr=True)`: it reads output only through
  `print_file`.
- **`hs wait`** (`TaskWaitApp`, `task.py:381-406`) polls the row and, with `--info`/`--status`, runs
  `TaskInfoApp` for metadata or the exit status. **It prints no captured output today** and has no
  option to; R5's mention of `hs wait` is satisfied only through `TaskInfoApp` (see Risks).
- **`core/remote.py`** (192 lines): `SSHConfig.from_config` (reads `ssh.config`), `SSHConnection`
  (`AutoAddPolicy`, no timeout), `get_file` (`sftp.get`), `put_file`, `RemoteProcess` and
  `BufferedTransport` (the dead transport code the `client-io-hygiene` seed names). paramiko's
  `SFTPClient.open(path, 'rb')` returns a file-like object with `read(n)`, so a stream without a
  local copy needs no new dependency.

## What R5 needs

1. Read the **row's** locator, not a recomputed path. One call, `core.io.open(locator, host=…)`,
   returns a readable binary stream for every registered scheme.
2. Stream bytes unchanged: write to `stream.buffer` (`sys.stdout.buffer`); keep P5's fallback for a
   text-only stream (tests that swap `sys.stdout` for `StringIO`): buffer, decode with
   `errors='replace'`.
3. A bare path (every 2.9 row, and every `file://` row this cycle writes — see `00-digest` D3) reads
   as `file://`: (a) the path itself if it exists here; (b) else, for compatibility with 2.9 readers,
   the reader's own flat `<lib>/task/<id>.<ext>` (where 2.9 SFTP copies and same-host-other-site
   outputs live); (c) else, when `client_host != HOSTNAME`, stream the path from `client_host` over
   SFTP (`SSHConnection(...).open_sftp()` then `sftp.open(path, 'rb')`), with no copy left behind.
   (c) is today's transport, unhardened (non-goal), behind `file://`.
4. `file://` with an empty host or `localhost` is the same as the bare path; `file://otherhost/path`
   goes straight to (c) with that host. Paths in a `file://` URL are percent-decoded
   (`urllib.parse.unquote` on the path part only).
5. `s3://` streams `get_object()['Body']` in chunks (P5's `stream`, recast as `open`).
6. Unknown scheme on a row → one-line `RuntimeError` naming the scheme (a newer peer's `tar://` or
   `stored://` row read by this release), exit non-zero, never a traceback.

## Pre-2.10 rows (R3, R8)

A 2.9 row holds `<client lib>/task/<id>.out` — an absolute flat path on the client host. Step 3
reads it where it is (no move, no re-shard: non-goal). The reader's flat path keeps 2.9's cache
behaviour readable but no longer writes to it.

## Risks

- **`hs wait` prints no output** (see above). Adding an output option to `hs wait` would be scope the
  GOAL does not list (and `run-srun-semantics` owns `hs run`'s shape). Planned reading: R5 holds for
  `hs wait` because every output it can show goes through `TaskInfoApp` → `core.io`. Recorded as an
  open question in PLAN.
- A 2.9 `hs info` reading a 2.10 row holding `s3://` or a sharded path recomputes its flat path and
  fails; R8 promises only the converse. Documented.
- SFTP still has no timeout and auto-adds host keys (non-goal: `client-io-hygiene`).
