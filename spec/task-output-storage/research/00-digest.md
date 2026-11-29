# 00 — Research digest: task-output-storage

*Consolidated 2026-11-27 from four briefs. Fan-out log: `01` (turso P5 extraction), `02`
(retrieval), `04` (spool, sharding, retention) were researched by the planner; `03` (launch and
relay configuration) by one read-only helper. Each decision below is a planner's call under the
foreman's delegated sign-off, dated 2026-11-27; PLAN.md §2.1 carries the rationale and the
alternatives rejected.*

| # | Question | Decision | Brief |
|---|----------|----------|-------|
| D1 | Where does the push run? | In the executor, a `PUT_OUTPUT` state after `release_resources()` (turso P5's placement), not a separate pusher thread | 01, 04 |
| D2 | Key names | `task.output` (text URL template, unset by default) and `task.spool_keep` (`INT_OR_NONE`, `COUNT_OR_NONE`, unset = keep everything) | 03, 04 |
| D3 | How is a `file://` locator written on the row? | As a bare absolute path (the canonical `file://` form); `file://[localhost]/path` URLs are accepted on read and as destinations | 02 |
| D4 | Shard layout | `<root>/<id[-4:-2]>/<id[-2:]>/<id>.<ext>`, trailing hex (random in UUIDv4 and v7) | 04 |
| D5 | Spool and default destination | Spool = `<lib>/task/` sharded, named by `TASK_*PATH`; with no destination the spool is the output and the push is the identity | 04 |
| D6 | Retention | One count policy for every scheme: unset keeps everything (default); `0` deletes a spool file once its push is recorded; `N` keeps the newest N per client. Deletes only a spool file whose push went elsewhere, was recorded, and whose copy `exists()` | 04 |
| D7 | What "recorded" means | The collector handed the bundle carrying the locator to the server (results have no ack; R8 forbids a wire change) | 04 |
| D8 | Relay capture | A relay's site clients capture when the relay's `task.output` is set; `--capture` (in the option floor) is passed by `zone_launch`; no new `hs relay` option | 03 |
| D9 | Reaching launched clients | `client_launch(output=…)` sets `HYPERSHELL_TASK_OUTPUT` in the launch env, the Open MPI forward list, and one ssh export word (the `HYPERSHELL_SERVER_AUTH` precedent), only when the cluster captures | 03 |
| D10 | Template and refusal | Expanded per task in `create_task` with `{id, attempt, group, client_host, slot, slot_count}` and the args; a failed expansion logs ERROR and keeps the spool path. The raw template must start with a registered scheme or `/`, else exit 3 at start; `s3://` without boto3 exits with `runtime_error` | 01 |
| D11 | `file://` put | Copy to `<dest>/<shard>/<id>.<ext>` through a temporary name and `os.replace`; identity when the target is the spool; a `file://` host other than `localhost` is refused at start | 02, 04 |
| D12 | Bare-path read order | The path here → the reader's own flat `<lib>/task/<id>.<ext>` (2.9 behaviour) → SFTP stream from `client_host`, no copy kept | 02 |
| D13 | Module shape | `core/io/` package: `__init__.py` (interface, registry, spool, keeper), `file.py`, `s3.py` | 01 |

Contradictions resolved: `01` (P5) deleted the spool right after upload; `04` and R6 move that to
"after the push is recorded" and behind the one retention policy (D6). `03` left "destination implies
capture at a relay" to the maintainer; D8 takes it, flagged for the foreman.
