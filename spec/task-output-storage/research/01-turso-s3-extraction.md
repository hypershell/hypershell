# 01 — Extracting the S3 backend from `feature/turso` P5

*Read-only research for `hs-plan`, 2026-11-27. Source: `git show 1d619254` (turso P5) and
`feature/turso:spec/turso/research/03-s3-output.md`. Nothing on `feature/turso` touched `core/s3.py`,
`tests/test_s3.py` or `tests/test_capture.py` after 1d619254 (`git log feature/turso -- …`), so P5 is
the whole as-built design. Its merge base with `develop` is fec16f80; the client hunks apply to
`develop` by hand (line numbers moved by ~40, `TaskState` and `start_task` unchanged in shape).*

## What P5 built (24 files, +1181/−32)

- **`core/s3.py` (133 lines), boto3-only, imported lazily.** `SCHEME`, `S3Error`, `is_s3_uri`,
  `split_s3_uri` (partition on the first `/`, never `urlsplit`: a `?`/`#` in a key stays in the key),
  `join_s3_uri` (prefix taken as a folder with or without trailing slash), `require_s3` (probe import,
  `RuntimeError` naming the `s3` extra), `make_client` (own `Session` per caller; connect 10 s, read
  60 s, standard retries ×3), `upload` (`TransferConfig`: multipart above 8 MiB, 8 MiB parts, 4
  threads; `ContentType`), `stream` (`get_object` → `iter_chunks` → binary out; every
  `ClientError`/`BotoCoreError` becomes one-line `S3Error`).
- **Client (`client.py`).** `capture_destination(capture, monitor)` reads `task.capture`
  (`PARAM_UNSET` default), refuses a non-`s3://` value with `ConfigurationError` (exit 3, names the
  source via `blame`) and a missing boto3 with `RuntimeError`; called in `ClientThread.__init__` and
  `ClusterApp.check_arguments` (fail fast before launch). `TaskState.PUT_OUTPUT = 14` (existing values
  unchanged) with an `actions` entry, entered from `wait_task`'s process-exit branch only, after
  handles close and `release_resources`; always returns `WAIT_RATE`. `create_task` expands the
  destination template after the resource check with `{id, attempt, group, client_host, slot,
  slot_count}`; a failed expansion logs ERROR and keeps output local (never `TASK_TEMPLATE_ERROR`).
  `put_output` loops over `CAPTURE_OBJECTS` (`outpath/out/text/plain`, `errpath/err/text/plain`,
  `csvpath/csv/text/csv`), uploads, sets the column to the URI, removes the spool file; on failure
  logs ERROR (task, URI, cause), keeps the spool and its path, never touches `exit_status`. One lazily
  made S3 client per executor.
- **Retrieval (`task.py`).** `print_file` branches on `s3://`: `require_s3`, flush, stream to
  `stream.buffer` (text-only stream fallback: buffer then decode with `errors='replace'`);
  `copy_remote_files` skips `s3://` entries so a mixed row still SFTPs the local one.
- **Packaging.** `s3 = ["boto3>=1.28.0"]` (the floor where `AWS_ENDPOINT_URL` joined the standard
  chain; verified at that floor on 3.14); dev group `boto3`, `moto[s3]>=5`, `flask`, `flask-cors`;
  CI install job extras gain `s3`; `uv.lock` regenerated.
- **Docs.** `config.rst` "Captured Output" (credentials from the AWS chain, S3-compatible pitfalls:
  IMDS stall → `AWS_EC2_METADATA_DISABLED=true`; boto3 ≥1.36 checksums vs older Ceph/MinIO →
  `AWS_REQUEST_CHECKSUM_CALCULATION`/`AWS_RESPONSE_CHECKSUM_VALIDATION=when_required`; path-style
  addressing), `[task] .capture` param ref, install `s3` extra, help snippets, `versionchanged`
  markers on client/cluster/info.
- **Tests.** `test_s3.py` (428 lines): `aws_env` fixture (dummy keys, AWS config files at
  `/dev/null`, IMDS off), moto `mock_aws` unit tests and a `ThreadedMotoServer` on a loopback port
  reached through `AWS_ENDPOINT_URL` for subprocess integration. `test_capture.py`: the file-path
  round trip (`--capture` → `hs info --stdout`), no capture → no paths, capture without destination
  ignores AWS.

## What changes on extraction

| P5 | This cycle |
|----|------------|
| `core/s3.py` standalone | `core/io/s3.py`, the `s3` backend behind the `core.io` interface; `stream` becomes `open` (a readable binary stream over `get_object()['Body']`), plus `exists` (`head_object`) and `delete` (`delete_object`) |
| `task.capture` key, s3 only | `task.output` key, any registered scheme (R2); the name `task.capture` is never released, so no compatibility alias |
| executor calls `s3.*` directly | executor calls `core.io.put` only (R1) |
| spool removed right after upload | spool kept until the push is recorded, then by the `task.spool_keep` policy (R6; see `04`) |
| `print_file` branches on `s3://` | `print_file` calls `core.io.open(locator)` for every scheme (R5) |
| flat `<lib>/task/<id>.*` spool | sharded spool (R3; see `04`) |

Keep verbatim: the timeouts and retry bounds, the per-executor client, multipart config, the
`split_s3_uri` rule, the "never touch `exit_status`" failure path, the moto fixtures, the docs
pitfalls list, the extra and its floor, and the `PUT_OUTPUT` placement (after `release_resources`,
so upload time never counts against `duration` or holds cores/memory).

## Risks carried over

- Upload time holds the executor thread (not its cores/memory), bounded by connect 10 s + read 60 s
  × 3 attempts per request. Shutdown latency grows by at most that per executor.
- `uv lock` needs network to PyPI; the build phase must run it where PyPI is reachable.
- Orphaned multipart parts after a crash are bucket lifecycle policy (non-goal, documented).
- EPEL/RHEL packaging of boto3 at the floor is unverified; the extra is optional.
