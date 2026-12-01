# AGENTS.md

Guidance for coding agents (Claude Code and others) working in this repository.
`CLAUDE.md` is a symlink to this file — edit `AGENTS.md`, never a separate copy. (`.claude`
is likewise a symlink to `.agents`, so Claude Code discovers the factory skills and settings
through it.)

This document is the operating manual: the architecture, the load-bearing invariants, and
the process rules an autonomous agent needs to make correct, safe changes here without
rediscovering them each session. When something below disagrees with the code, **the code is
ground truth — fix this file.**

---

## Project

HyperShell is a distributed, high-throughput many-task engine for HPC / embarrassingly
parallel workloads. You give it a flat list of **shell commands**; a server pulls pending
tasks from a SQL database, bundles them, and pushes them over an encrypted TCP queue to
elastic clients that spawn subprocesses and return results. State lives in the database
(SQLite or PostgreSQL). There is **no DAG engine and no required Python API** — that is a
deliberate design choice (see `docs/landscape.rst` for how HyperShell relates to GNU
Parallel, HyperQueue, Balsam, HTCondor/Pegasus, etc.).

Console entry points (`pyproject.toml [project.scripts]`): **`hs`** → `hypershell:main`,
**`hsx`** → `hypershell:main_x` (prepends `cluster`, i.e. `hsx` == `hs cluster`), and legacy
**`hyper-shell`** → `hypershell:main` (keep all three).

## Environment & working rules

- **`del`, not `rm`** — `rm` is blocked in this environment; use `del <path>` (reversible
  trash; directories work with no flags).
- **Commit only when explicitly asked.** When you do: branch off **`develop`** (this is a
  git-flow repo: `develop` is the working branch, `master` is release). Never commit straight
  to `master`.
- **Squash-only merges** (`gh pr merge --squash`; merge-commit and rebase are disabled,
  branch auto-deletes). Commit subjects follow `[category] Imperative summary`. Common
  categories (see `git log`): `feature`, `fix`, `docs`, `ci`, `refactor`, `test`, `release`
  (version bumps or rebuilt assets like man pages), and `harness` (the `.agents/` factory).
  This set is **not closed** — coin a new lowercase category when one genuinely fits. **Do not
  add a `Co-Authored-By:` trailer** — a deliberate repo convention (we don't want the authoring
  model recorded on every line of the commit log). End PR **bodies** with the Claude Code
  generation line.
- **Version is single-sourced from `pyproject.toml`** (`hypershell.__version__` reads it).
  Never hardcode a version elsewhere.
- **The command-line interface is an invariant** (maintainer, 2026-11-29). Any change to a
  command's options or arguments needs the maintainer's explicit approval, recorded with its date
  in the cycle's GOAL Clarifications (or the fix's seed) before it is built. That covers adding,
  removing or renaming one, and changing its meaning, its default, or the combinations it accepts
  or refuses. A launched client is given the options of the launching release; there is no option
  floor. A client too old for an option it is given fails at launch (the cluster exits 5) rather
  than silently ignoring what was asked.
- A feature/CLI change is expected to update, in the **same commit**, the affected
  `docs/_include/*.rst` help snippets and the shell completions under `share/`.
- A **user-visible** change also updates, in the same commit, the prose page that describes it,
  and marks the passage with `.. versionadded::` or `.. versionchanged::` naming the release line
  it ships in (`2.9.0`, never an alpha). Its user-facing note goes in the PR's
  squash commit body, which `hs-publish` drafts, not in a docs file. The marker's `:pr:` link is
  added at the next release, once the squash commit carries the number; see § Docs.

## Commands

Dependency management is `uv` (`uv.lock`, `[tool.uv]`, `dev` + `docs` groups sync by default).

```bash
uv sync                                  # install all deps (dev + docs)
uv run hs --help                         # main CLI
uv run hsx --help                        # alias for `hs cluster`

uv run pytest -v                         # full suite
uv run pytest -v tests/test_server.py    # one file
uv run pytest -v -k "pattern"            # by name
uv run pytest -v -m unit                 # marker: unit | integration (see below)
uv run pytest -v -n auto                 # parallel (pytest-xdist)

uv run sphinx-build docs docs/_build     # build docs (Furo/RST)
```

**Supported Python is 3.11–3.14** (`requires-python = ">=3.11"`; CI matrix + classifiers are
3.11–3.14). 3.9/3.10 are **not** supported — do not reintroduce compatibility shims for them.

## Repository map

Top-level package `src/hypershell/`:

| Path | Responsibility |
|------|----------------|
| `__init__.py` | `HyperShellApp` (cmdkit `ApplicationGroup`) + the `commands` dict that wires every subcommand; `main()`/`main_x()`. **All CLI wiring lives here — there is no `cli/` package.** |
| `submit.py` | `SubmitApp` / `SubmitThread` / `LiveSubmitThread` — ingest commands from stdin/files, assign UUIDs, parse `# HYPERSHELL:` tags, write task rows. Also the source-gating for safe re-submission (`--restart`/`--repeat`/`--update`): `GatedSource`, `source_fingerprint_and_count`, `apply_source_gate`. |
| `server.py` | `ServerThread`, the `Scheduler` FSM (load/pack/post bundles), and `HeartMonitor` (client eviction + task revert). |
| `client.py` | `ClientThread`, `ClientScheduler` + `TaskExecutor` FSMs — pull bundles, run subprocesses, emit heartbeats, return results. |
| `task.py` | The top-level `info`/`wait`/`run`/`list`/`update` apps, incl. exit-status-colorized `hs list`, and the legacy `task` group (kept until v3). |
| `core/` | Shared infrastructure (see below). |
| `data/core.py` | SQLAlchemy engine/`Session`, DB-URL construction, provider selection. `InitDBApp` (`hs initdb`) and the `initdb`/`checkdb`/`ensuredb` helpers live in `data/__init__.py`; the schema-upgrade step in `data/upgrade.py`. |
| `data/model.py` | `Entity` base + `Task`, `Client`, and `Source` ORM models (`Source` records submission provenance for re-submission gating; `DIRECT_SOURCE_ID`/`STDIN_SOURCE_ID` are reserved source ids). **Most query/state logic lives as `Task` classmethods here.** |
| `cluster/` | `__init__.py` (`ClusterApp`/`hsx`), `local.py` (`LocalCluster`), `remote.py` (`RemoteCluster`, `AutoScalingCluster`), `ssh.py` (`SSHCluster`), `launch.py` (`client_launch()`, the one launched-client builder; `LaunchActuator`), `demand.py` (per-zone autoscaling demand: `read_zone_loads`, `fleet_demand`). |
| `relay/` | `hs relay`: a site's link to an upstream server. `__init__.py` (`RelayApp`, `RelayThread`: composition, supervision, shutdown order, signal handlers), `upstream.py` (puller, returner and heartbeat FSMs; one upstream identity per served zone), `store.py` (relay-only tables `relay_task`/`relay_result` on their own `MetaData`; durable insert, outbox), `site.py` (site cluster and per-zone fleets, their topology-following `SiteScaler`, credential fence). The reconnecting upstream link is `core/reconnect.py` (`UpstreamLink`). |

`core/` modules: `sys` (import-time `sys.path` sanitizer), `config`, `logging` (also
`DISTRIBUTED_ROLES`, the commands that write a log of their own), `signal`,
`exceptions`, `fsm` (`StateMachine`), `thread` (`Thread` base), `queue` (transport +
TLS-aware manager), `tls` (`TLSConfig`, cert generation), `heartbeat`, `template`, `tag`,
`types` (JSON `serialize`/`deserialize`), `resource` (per-node resource accounting),
`remote` (paramiko SFTP for task-output retrieval), `io` (captured output, a package: the
`Destination` interface and scheme registry, the sharded spool, `SpoolKeeper`; backends
`io/file.py` (`file://`, bare paths, SFTP reads through `remote`) and `io/s3.py` (`s3://`, boto3
imported on use, the `s3` extra); every read and write of task output goes through it),
`platform` (site paths), `pretty_print`, `uuid`. **There is no `core/cipher.py`** — TLS is entirely `core/tls.py` + `core/queue.py`
(`ciphers` is just an OpenSSL-string field on `TLSConfig`).

Two repo-level trees sit outside the package: **`.agents/`** — the spec-driven "software
factory" (the `hs-feature|plan|build|review|publish` lifecycle skills plus three operational siblings —
`hs-harness` (meta/maintenance), `hs-roadmap` (retire landed seeds, keep `ROADMAP.md` true) and
`hs-release` (version bumps / releases); `factory/` methodology,
invariants, EARS/templates, a non-Claude harness
`portability.md` contract, and the `bin/` FSM + `meta_status.py` scripts; `.claude` symlinks here);
and **`spec/{slug}/`** — the committed, dated
per-feature design records (`GOAL.md`/`PLAN.md`/`TECH.md`/`REVIEW.md`, plus a `META.md` harness-feedback
log) the factory produces and **retains on merge**. `AGENTS.md` remains ground truth; `spec/{slug}/` is
a point-in-time record of intent. See `.agents/factory/methodology.md` and the lifecycle note under
"Working on this codebase as an agent."

Two more repo-level paths carry work that is **not yet in flight**:

```
issues/{slug}.md   # deferred code work, pre-shaped; /hs-feature promotes one into a GOAL
ROADMAP.md         # the ordered index of future cycles — one entry per issue
```

**Where a deferral goes — five homes, one rule each.** A pass that decides *not* to fix something
must still record it, and the destination is not a matter of taste:

| File | Holds | Written by |
|------|-------|------------|
| `spec/{slug}/META.md` | **Harness/skill feedback only** — "was this the *factory's* fault". Never code follow-ups. | the lifecycle skills |
| `issues/{slug}.md` | **Deferred code work**, pre-shaped from [`templates/ISSUE.md`](.agents/factory/templates/ISSUE.md) | whoever defers it |
| `ROADMAP.md` | the **ordered index** — one entry per issue, `**Seed:**` pointing at the `issues/` file | whoever defers it |
| `.security/issues/{slug}.md` + `.security/ROADMAP.md` | the same two things for **unremediated security findings** — gitignored, never published | whoever defers it |
| `spec/{slug}/` | work **actually in flight** | the lifecycle skills |

An `issues/{slug}.md` is a *candidate, not a contract*: `/hs-feature` promotes it into
`spec/{slug}/GOAL.md`, and that promotion is where appetite, non-goals and the R-IDs get
negotiated with a human. **Never copy one into a `GOAL.md` verbatim** — `hs-review` grades a GOAL,
and a proposal nobody accepted is not a contract. The `status:` field is the guard: `unshaped`
(raw deferral — evidence captured, nothing agreed), `shaped` (already negotiated with a human, but
**not yet accepted into a cycle**), `adopted:{slug}` (promoted; `spec/{slug}/` owns it now, and the
record stays *while the cycle is in flight* so the ROADMAP index does not dangle). Two further
values close a deferral **without** shipping — `declined` and `accepted-behaviour` — and those are
terminal records, indexed under `ROADMAP.md` § *Settled questions* rather than as cycles.

**A deferral is retired, not kept forever.** When the cycle that adopted a seed lands on `develop`,
`/hs-roadmap` deletes the seed and removes its `ROADMAP.md` entry: `spec/{slug}/` is the retained
account and git history holds the file. Retire only on evidence the cycle *landed* — an
`adopted:{slug}` marker proves a cycle started, never that it finished. The security lane inverts
this: nothing under `.security/` is ever deleted, because it is gitignored and a deletion there
leaves no history to recover from, so a remediated seed or finding keeps its file, moved aside into
`.security/retired/`, the finding's own `status:` line records its closure, and its
`.security/ROADMAP.md` entry moves out of the ordered queue. `.security/README.md` governs the lane's
retirement in detail.

**The security lane is not optional.** A deferral that describes an *unremediated* weakness — a
live exploitable mechanism, an attack path, or enough evidence to reconstruct one — goes in
`.security/`, which is gitignored along with `.local/`. Publishing a standing roadmap of live
vulnerabilities hands an attacker a work plan. The *fixes* land as ordinary public commits and PRs
when they ship; only the inventory of what is still open stays private. Inside that lane,
`.security/README.md` + `findings/F*.md` hold the evidence (each finding's `status:` line is the
record of where it stands, and `.security/STATUS.md` summarises them), `.security/retired/` keeps
what has been remediated, and `.security/ROADMAP.md` is the ordered remediation index — the same
convention as the public lane, hidden. When in doubt which lane an item belongs to, use
`.security/` and ask.

This coexists with the **GitHub tracker**: a GH issue is the public-facing ticket,
`issues/{slug}.md` is the pre-shaped spec behind it, and the two may link to each other. Neither
replaces the other.

## Architecture & data flow

```
submit ─writes rows→ [DB] ←reads pending─ server(Scheduler FSM) ─stages→ [zone pools] ←request─ client(ClientScheduler)
                       ▲                                                                      │ spawns subprocs
                       └──────────────── server writes exit/timing/output back ──────────────┘ returns results
```

The queue exposes four threading `queue.Queue`s served in-process by the manager's request
handling: `scheduled` (task bundles submitted live, without a database), `completed` (results),
`heartbeat` (client liveness), `confirmed` (bundle acks); and one `Dispatcher` (`core/dispatch.py`),
whose two remotely callable methods are `request`, which hands work to clients, and
`takes_submissions`, which `hs submit -q` calls to learn whether the server serves its live queue
(only a server without a database does). The scheduler stages stamped tasks in one pool per zone;
a client calls `request` with its id, zone and advertised size, and the call runs on the handler
thread of that client's own connection and returns, on it, up to that many tasks
cut from its zone's pool (JSON text both ways, bounded wait, first-come-first-served). There is no manager child process: `QueueServer.start` runs its own
accept loop around the stock `multiprocessing.managers.Server` on daemon threads of the server
process (`core/queue.py` `_InProcessServer`), whose handler threads and the server's own threads
share the same queue objects. That loop leans on CPython privates; `tests/test_queue.py`
`TestPrivateInternals` pins them. Remote clients see a pinned nine-method surface (`QUEUE_EXPOSED`)
on the queues and a pinned four-method surface (`DISPATCH_EXPOSED`: `request`,
`takes_submissions`, `topology` and `handback`) on the dispatcher; `tests/test_dispatch_version.py` pins the latter, so a
method added to or dropped from that RPC surface fails a test. Every message on it is encoded by the
queue's codec (`core/codec.py`): JSON over a closed vocabulary of plain values, never pickled.

**Two modes change the picture — check for them before assuming DB behavior:**
- `in_memory` (in-memory SQLite): the `Scheduler` is `None` and the server **skips all DB
  writeback, retries, revert, and group-gating**. Guard every server-side DB write with
  `if not self.in_memory:`.
- `no_confirm`: disables orphan recovery (client id is never stamped), so a dead client's
  tasks are **not** rescheduled.

## Task lifecycle contract (read before touching `data/model.py`)

There is **no status enum** — task state is a function of nullable columns:

- **unscheduled**: `schedule_time IS NULL`
- **in-flight / interrupted**: `schedule_time` set, `completion_time IS NULL`
- **done (terminal)**: `completion_time` set
- **cancelled (terminal)**: `exit_status == CANCEL_STATUS` (`-1`, `data/model.py:49`) **and**
  `completion_time` set

Every new query must reproduce these predicates exactly. Setting `schedule_time` without
eventually setting `completion_time` creates a task that `revert_interrupted()` re-runs on the
next server start.

**`exit_status` is overloaded** — respect the reserved ranges:

| Value | Meaning |
|-------|---------|
| `0` | success |
| `> 0` | real process exit code |
| `-1 .. -64` | killed by signal N (`-N`); **`-1` = `CANCEL_STATUS`** (collides with SIGHUP death) |
| `-1001` | `TASK_TEMPLATE_ERROR` — template expansion failed, task never ran; never retried (`data/model.py`) |
| `-1002` | `TASK_RESOURCE_ERROR` — more cores or memory than the client has in total, never ran; never retried (`data/model.py`) |

**New internal "never ran" sentinels go below `-1000`. Never use `-1..-64`** (reserved for
signal deaths).

**Retry model:** retries are **new rows** (`attempt+1`; the new row's `previous_id` names the
old row, which gets `retried=True` and `next_id`) — never mutate a row in place to retry.
`attempts == max_retries + 1` and this relationship spans `server.py`,
`Task.query_retryable`/`select_failed`/`count_retryable`, and `Task.increment_group` — change them
together. **Every failure/retry/count-as-failed query MUST filter `exit_status != 0 AND
exit_status != CANCEL_STATUS`**, or cancelled tasks get resurrected.

A task that never ran (`NO_RETRY_STATUSES`: `-1001`, `-1002`) is never retried, whatever the
retries: `Task.__awaiting_retry`, which feeds the retry selection, the retry mark, `count_retryable`,
`count_retryable_by_zone` and so the autoscaler's demand, excludes it, and `Task.increment_group`
counts it as failed on any attempt (not only at `attempt >= attempts`), naming it "not retried
because they did not run". The gate keeps its own filter: reusing the retry tuple would hide these
rows from it. A retry is built by `Task.new_retry` from its task's `Task.retry_columns` as stored
(command, tags, group, fingerprint, source, zone, cores, memory, timeout), never through `Task.new`,
so nothing is re-parsed and no tag sets a column. Every Python API `max_retries=None` resolves
through `server.configured_retries()` (`server.attempts - 1`, read when called), as `hs server` and
`hs cluster` do.

Nothing in the schema prevents a doubled retry. A failed row is retried once because the
server's single Scheduler thread is the only caller of `Task.next`, and `Task.query_retryable`
(under `select_failed`) skips rows already marked `retried`. **Unguarded**, adding a second retry
row with the same `previous_id`: a reset `retried` flag, from `hs update`. Two servers on one
database (unsupported) no longer double a retry, because each retry row commits only with its
conditional `retried` mark, and a dispatch stamp lands only on a row still unscheduled. They can
still run a task twice: a server that starts while another runs reverts that server's in-flight
tasks (`Task.revert_interrupted`) and dispatches them again.

The retry rows and their `retried` marks commit in one transaction, so a process killed between
them leaves neither, and the failed row is retried in a later round.

A returned result writes only its result columns (`Task.result_columns`), and only for its current
assignment: the row's `schedule_time` as dispatched, while `completion_time` is NULL
(`Task.apply_results`). A stale or duplicate result is logged and dropped, so a late result from an
evicted client cannot reopen a retried or cancelled row.

A confirmation writes `client_id`/`client_host` only while `completion_time` is NULL
(`Task.confirm_all`): one that arrives after the result, or after a cancel, leaves the row as it is,
so the result's attribution stands.

Pre-2.9 SQLite databases keep `UNIQUE` on both columns, because SQLite cannot drop them without a
table rebuild. Normal operation never trips them; in the case above they raise
`IntegrityError` instead.

**Group-gating can stall by design:** `increment_group` won't advance while the current group
has incomplete tasks or failures still awaiting retry, so one permanently-failing task halts the
group (and, in non-`forever` mode, the server). This is intended; don't "fix" it without
understanding it. Once the group clears, the next group is the smallest one with incomplete
tasks, which may be lower when tasks arrive late. File input to `hs cluster`/`hs server` is
submitted in full (the whole file) before the scheduler starts, so its groups run in order. Stream
input is best effort: a late lower group runs after the current one, with a warning. A task group
must be a non-negative integer: `ensure_group` accepts an `int` (not a `bool`) from 0 to the top of PostgreSQL's 32-bit range,
from an inline or tag-only `group:` tag, `-t group:…` (exit 2, before any input is read) or a
`--from-json` `group` key, and anything else raises `TaskGroupError` (exit 5) naming the value and
its line or record; `hs update group=VALUE` and `hs update ID group VALUE` take it by `parse_group`
(exit 2, before counting or writing), and every other column `hs update` writes is read by its kind
through `COLUMN_KINDS` (`task.py`; the ranged ones by `SETTINGS` entries) before counting or writing,
so a new `Task` column gets its kind there in the same commit (pinned by
`set(COLUMN_KINDS) == set(Task.columns)`); `Task.new(group=…)` is the caller's and stays unchecked, and a retry
(`Task.new_retry`) copies its task's stored group, a legacy text group too. Task input (an inline or tag-only directive, `-t` on `hs submit`/`hs run`, a `--from-json` key)
sets every **declarable field** (`DECLARABLE`: group, zone, cores, memory, timeout), never a tag of
that name, with `KEY:VALUE` or `KEY=VALUE` read by the one token reader `hs update` uses
(`core/tag.py`: `split_token`, `read_token`, `check_tag`; `read_input_tokens` and `FIELD_READERS` in
`model.py`): `=` refuses a key one edit from a task column and a column that is not declarable
(`TaskTokenError`), `:` keeps any other key a tag, and `Task.new` pops the five before checking the
remaining tags. A zone from input is stored as `zone_id(name)` and recorded by `Zone.ensure` on the
writing thread before its first task (`DatabaseCommitter`; `submit_one` and `hs run` before the add);
with no database (`--queue`, `--no-db`, none configured) it is refused like a bad group, and
`hs cluster` without `--autoscaling` warns once per input zone its clients do not serve. Read-in-full input (a named file to `hs submit`, `hs cluster` or `hs server`,
`--from-json`, arguments, and `hs submit` stdin with a database, read by `read_in_full`) is scanned
whole by `scan_task_lines` before any write, with or without a database; on a stream the `Loader`
(`refuse_lines`) logs an ERROR for the offending line and reads on, leaving the run's exit status
alone. With a database, `hs submit` refuses a task below the **reached group**
(`Task.reached_group()`: the highest group the current pass has scheduled, read from task columns;
none once every task has finished), all or nothing with exit 2, and without `-g` it takes the
reached group when the most recently scheduled group is below it. `hs cluster FILE` and
`hs server FILE` refuse the same way before anything is inserted, with
`Task.reached_group(in_flight=False)` (their scheduler reverts in-flight rows at start) and, for
`hs cluster`, the re-submission gate's skip set left out: the gate decides (`decide_source_gate`,
reads only), the reached group is checked, and only then `GateDecision.commit` writes the Source
row. The reached group may under-estimate (the late-group warning covers it) but never
over-estimates from the columns alone; keep it that way. **A
non-`forever` scheduler stops for having run out of work only once its submitter has ended and
every task is terminal** (`Scheduler.load_bundle`). It also stops, input open or not, when a group
fails permanently while a task waits in another group (above), and on SIGUSR1/SIGUSR2; each takes
effect on its next pass, within `server.poll`, not during a back-off, except that the out-of-work
stop also takes effect when the result that finishes the run lands: a pass that loads nothing with
the input ended arms before its counts, and once enough results have landed the receiver reads the
same counts and wakes the scheduler (`Scheduler.results_landed`), whose next pass stops. To decide
it is out of work, it reads `submission_complete()` before the counts (a submitter ends only after
its last commit, so its rows are then visible), and with every task done and the input still open it
backs off without `increment_group`. A failed group with no task waiting in another group is the
same case (a result can land between the count and `increment_group`): it backs off while the input
is open and stops without the halt once the input has ended. So neither a pause in a stream nor a
failed task with no retry left ends the run early. The server wakes it once the submitter has ended.

## Concurrency model (read before touching `server.py`, `client.py`, `core/fsm.py|thread.py|signal.py`)

Long-running work runs in **daemon threads** (`core/thread.py`) driving **state machines**
(`core/fsm.py`). This is the single most error-prone area and the concurrency primitives have
**no dedicated unit tests** — edit with care.

**Authoring an FSM + Thread:**
- Subclass `StateMachine` with a `State` enum that includes a **`HALT`** member; every
  non-HALT state returns the next `State` and has an entry in the `actions` dict.
- Subclass `Thread` and implement `run_with_exceptions`. **Override `stop()` to call
  `self.machine.halt()` before `super().stop()`** — the base `Thread.__should_halt` flag is
  vestigial and does **not** stop an FSM.
- **`fsm.py` does NOT poll signals.** `StateMachine.next()` only checks its private halt flag.
  Signal polling is **manual** — individual scheduler action methods call `check_signal()`
  (see `server.py`, `client.py`). A new state does not observe signals unless you add the poll.
- **Every blocking queue op inside a state must use a finite timeout and re-enter its state.**
  That timeout is your shutdown-latency bound; unbounded blocking hangs the process (daemon
  threads only die at process exit).
- Shut down with `stop(wait=True)` so `join()` re-raises captured thread exceptions.

**Shutdown/sentinel ordering is load-bearing.** Preserve the exact ordering in
`ServerThread`/`ClientThread` (client: scheduler → executors → collector → spool keeper →
heartbeat, the keeper after the collector because it needs the collector's last recorded report;
server: submitter → scheduler → `dispatcher.finish()` (where per-client sentinels on `scheduled` used to
be posted: clients drain their zone's staged tasks, then are told to shut down) → heartbeat join →
staged revert (`ServerThread.revert_staged`: rows still staged, never delivered, go back to
unscheduled) → late hand-back revert (`ServerThread.revert_handed_back`: what relays handed back
once scheduling had ended goes back to unscheduled, each only while still that relay's) → sentinels
to receiver/confirm) and the submit flush
(`loader.join()` then `queue.put(None)`). Reordering drops the last results or hangs a join.
**A staged revert never touches a completed or cancelled row.** Both staged reverts, at shutdown and
when a zone's last client leaves (`Scheduler.revert_unstaged`), go through `Task.revert_staged`: a
conditional update per row on `completion_time IS NULL`, so a row cancelled while staged stays
cancelled and a deleted one is skipped; under contention it is re-run only while a fresh read finds
the row still without a `completion_time`. Never revert staged ids with the unconditional `Task.revert_all`.
The stream sentinel is `make_sentinel()` (`serialize(None)`); consumers detect end-of-stream
by dequeuing it. **Remote-queue payloads go through `serialize_tasks`/`deserialize_tasks` and
`heartbeat.pack` (JSON) — never put a live object or a literal `None` on a remote queue.**
A payload's fields decode by their declared column type (`Entity.from_json`): only a column
declared `datetime` in `columns` is read as a time, every other value stays as sent, so a line or
a returned command that looks like a date stays text. A new `DateTime` column is declared
`datetime` in `columns`, or it arrives as text.

**Resource accounting** (`core/resource.py`) is process-global mutable state under
`executor_lock` and assumes **one `ClientThread` per process**. `acquire`/`release` must be
balanced; tasks that early-exit (template/resource error) never acquire, so must never release.

## Signals

`register_handlers()` installs a cooperative handler for **`SIGUSR1`, `SIGUSR2`, `SIGHUP`
only** (no-op on Windows). **`SIGINT`/`SIGTERM` are deliberately not captured** — Ctrl-C
raises `KeyboardInterrupt`, handled by cmdkit's `Application.main`, *not* the `check_signal()`
path. Graceful cooperative drain is driven by USR1/USR2/HUP.

`signal.RECEIVED` is a **process-global, sticky** module flag shared across all threads: it is
only reset on the SIGHUP log-rotation path. USR1/USR2 are intentionally never reset — once
seen they steer every polling FSM toward shutdown. **Do not add stray `reset_signal()` calls.**

**The relay carve-out (sanctioned, `hs relay` only).** A relay process installs its own handlers
(`relay/__init__.py`, from the main thread, for the life of the process; one relay per process):
- **SIGUSR1/SIGUSR2 drain the relay through its own handler and never set `RECEIVED`.** The stock
  flag would stop the relay-local scheduler at once and strand the site's backlog; the relay's
  handler only ends pulling (`DRAIN`), and the site finishes what the relay holds.
- **SIGTERM is caught** (`install_terminate_handler`): it raises `RelayTerminated` in the main
  thread, the relay stops its parts, ends its site clients and removes the site's configuration
  copy, then the signal is **re-delivered with its default action**, so the process still dies by
  SIGTERM (`end_by_signal`). The handler resets SIGTERM to its default first, so **a second SIGTERM
  ends the process at once** (and, like SIGKILL, leaves the site config copy behind).
- No other command captures SIGTERM, and none of this goes through `check_signal()`. Don't run
  another app in-process after the relay's handlers are installed (they are never restored).

## Queue transport & security

- **TLS is ON by default** (`config.server.tls.enabled = True`, `core/config.py:144`).
  `cert`/`key`/`cafile` default to `'<auto>'` and are materialized as a self-signed cert on
  first server start under the site lib dir. Disable only with `--no-tls` (represented
  internally as `tls=None`). There is **no `cipher.py`**.
- **Auth is ALWAYS required.** The shared key gates the queue via a multiprocessing HMAC
  challenge/response (the key never crosses the wire). The server **refuses to start** with
  the placeholder key `DEFAULT_AUTH = '<not-secure>'` and enforces `AUTH_MINIMUM_LENGTH`
  (≥16) and `AUTH_ALLOWED_CHARS` (`[A-Za-z0-9._+/=-]`). Never weaken these; never remove the
  authkey to "disable TLS" (pass `tls=None` instead).
- **The server process hosts the manager.** Queue connections, the HMAC handshake and the TLS
  handshake are handled by threads of the server process itself (not a forked manager child). The
  server's TLS context lives on its own listener, never in the process-wide slot that clients
  install (`core/tls.py` `install_process_context`), so a same-process client with another TLS
  config cannot affect it. The framing, auth and TLS behaviour are those of the stock manager;
  each message inside the framing is the queue codec's (see *Wire format*). A failure to start serving (unsupported CPython internals, bind or listen error)
  raises `QueueServerError` from `QueueServer.start`, which `ServerThread.start` re-raises. Since
  every connection's descriptor lives in the server process, the accept loop refuses a connection
  that would use the last `RESERVE` descriptors below the soft open-file limit (one WARNING per
  interval), so the database and logs keep working; a server TLS context that cannot be built is
  logged once at ERROR and connections fail closed. With TLS the in-process accept loop only
  accepts the TCP connection: its handler thread runs the TLS handshake and closes the connection
  unless it completes within `server.tls.handshake` (default 30 s, refused at start unless greater
  than 0 and at most one day, and checked only by a server that uses TLS) of the accept
  (`core/queue.py` `handle_pending`). A queue client's proxy finalizer (its decref)
  can run on any thread the cyclic GC picks, server threads included. So once `QueueClient.connect`
  has made a proxy, a decref finalized on the server side goes to the `hypershell-queue-decref`
  thread, which the process's first server starts (`core/queue.py` `_decref`). The server side is
  decided by thread, never by address: every thread an in-process server starts (accept loop,
  handlers, stop, the sender), any thread inside a server's start or stop, any thread in a TLS
  handshake with a queue server (a forked manager's accept loop runs it inline; an in-process server
  runs it on the connection's handler thread), and any thread that `threading`
  has not registered as started: a new thread before its mark, one past its unregistration, or one
  that `threading` did not start (an entry left under a reused identifier by an ended thread does not
  count). Every other decref is the stock one, on the finalizing thread. A forked child drops the marks and waiting decrefs it inherits.
- **Every queue TCP connection sets `TCP_NODELAY` on both ends where the platform allows it**
  (`core/queue.py` `_no_delay`): TLS in `SecureListener.accept` and `secure_client`, cleartext
  in `_PlainListener.accept` and `_plain_client`, each handing over a `_PlainConnection`. The
  listener reaches the stock connection's socket through a duplicated descriptor (skipped where there
  is none, as on Windows) and puts back the descriptor's blocking mode, which a process default
  socket timeout would otherwise clear; the client dials its own blocking socket. The client writes twice before a read (the handshake's last message, then
  its first request); the server does so only under TLS 1.3 (its session tickets, then the
  challenge). With Nagle's algorithm on, that second write waits out the peer's delayed ACK (about
  40 ms on Linux) on every new connection. It is a socket option only; the wire is unchanged.
- **Wire format:** the multiprocessing `BaseManager` RPC envelope (each request, reply and proxy
  token) is encoded by **`core/codec.py`**: JSON over a closed vocabulary (`None`, `bool`, `int`,
  finite `float`, `str`, `bytes` as one code point per byte, tuple, `list`, `str`-keyed `dict`,
  `Token`, `queue.Empty`/`queue.Full`/`RemoteError`; any other exception crosses as `RemoteError`
  text), at most 8 containers deep and 64 elements wide. Both connection classes override only
  `send`/`recv` (`_EnvelopeCodec`); the 4-byte framing and the HMAC challenge are the stock ones.
  A message outside the vocabulary closes its connection: a server logs one WARNING naming the peer
  and serves the rest; a client raises `QueueVersionError` (fatal, exit status 5). A server's
  connection takes its first request through `_recv_request` (armed by `_ManagerServer`, the server
  class of every queue manager): one not naming a `Server.public` request is refused the same way,
  checked explicitly so it holds under `python -O`. Never rely on an `assert` for a peer's input. A
  `RemoteError` carries at least one text; one without is refused. A pickle frame
  (first byte `0x80`, a release before 2.9.0a10) is never decoded: a server answers it with the one
  fixed `OLD_PEER_REPLY` and closes; a client raises `QueueVersionError`. Nothing re-enables pickle
  decoding. A `QueueClient` builds every proxy from its own method lists (`QUEUE_EXPOSED`,
  `DISPATCH_EXPOSED`) through `_ClientProxy`, never `AutoProxy`: the method names a server's `create`
  reply offers are only compared with the client's own, and any outside them raise `QueueVersionError`
  (a server offering fewer gets a proxy with fewer, which the relay's `getattr` lookups of `topology`
  and `handback` rely on). A `#PROXY` reply on a client's connection, as a tuple or as a list, is
  refused like a message outside the vocabulary, since a queue client never asks for one. Never
  register a client typeid without its own method list. HyperShell's **payloads are JSON** too
  (`core/types`, `serialize_tasks`, `heartbeat.pack`), carried as opaque `bytes`/`str` leaves of the
  envelope: two layers, don't conflate them. A peer holding the key can still call the exposed queue and dispatcher methods.
- **No mTLS** — the server authenticates to the client, the client authenticates via the
  shared key; there is no client-certificate identity (`verify_mode=CERT_NONE`).
- **Distributed-TLS pitfall:** `'<auto>'` only works on a single host / shared filesystem. A
  remote client with default config generates *its own* self-signed cert and pins to it, so
  verifying the real server fails. Distributed TLS needs a shared cert, `server.tls.cafile`,
  or a `fingerprint` pin. **Cert/key material is not forwarded to launched clients** — only
  the disabled state (`--no-tls`) is propagated.
- **Auth-token handoff:** each cluster launch mints a fresh `secrets.token_hex(64)` and
  **never puts it on a command line** (no `-k` in any launched argv, local or remote).
  Launcher modes (`--launcher`, `--mpi`, `--autoscaling`) hand it over in the launched
  process's environment as `HYPERSHELL_SERVER_AUTH`, so the launcher must pass the environment
  through; only an Open MPI launcher also names it for Open MPI (`is_mpi_launcher()`: the
  first word's base name is `mpirun`, `mpiexec`, `orterun`, `prterun`, or `mpirun`/`mpiexec`
  with a dotted suffix; `srun mpirun` is not one) through `OMPI_MCA_mca_base_env_list`, or
  `-x HYPERSHELL_SERVER_AUTH` when the launcher args already hold `-x` (or `--x`, either
  with `=`). `--ssh` writes it to ssh's standard input with a forced `-T` (a bare `-n` in the
  ssh args is dropped), and a remote `sh` step reads it into that variable and `exec`s the
  client; `--env` exports are built by `ssh_env_exports()` from the variables themselves,
  every key variable dropped by name first (`is_key_variable()`: every form of `server.auth` and
  `relay.upstream.auth` recognised by the matcher) and every value `shlex.quote`d, so they never
  carry it. Every launch (`ClientLaunch.start()`) drops every key variable from the launched
  environment before it sets the run key. The launching process's
  own `os.environ` is never modified; `ClientLaunch.env`/
  `stdin` are `repr=False` and `describe()` (redacted, including any word that, parsed as a
  shell parses it, assigns `HYPERSHELL_SERVER_AUTH`) is the only thing logged. The client
  never passes a key variable (by `is_key_variable()`), or its name in the Open MPI list, to a
  task's environment (`task_env()`) or to a `{% %}` template command (`Template(shell_env=
  inherited_task_env)`). A task gets the key only explicitly: `config.export` (a key the
  operator holds; never a run's minted key), or a `{= =}` lambda, which is client-side Python
  with `os` exposed and reads the client's environment on purpose. Tasks run as the client's
  user, so this keeps the key out of inherited environments, not out of reach of code that
  looks for it. The full posture is `docs/security.rst` (authoritative).

## Cluster orchestration

- `LocalCluster` embeds server + clients in one process group.
- `RemoteCluster` launches clients via an external launcher (MPI/Slurm/…); `AutoScalingCluster`
  grows/shrinks the client fleet (staggered launch, scale-to-zero).
- **`SSHCluster` shells out to the plain `ssh` binary via `subprocess.Popen`** (one process
  per host; `config.ssh.args` for options), with `a[00-32].cluster` nodelist expansion.
  **paramiko is NOT used here** — paramiko lives only in `core/remote.py` for SFTP task-output
  retrieval. (The `docs/security.rst` claim that `SSHCluster` uses paramiko is inaccurate.)
- **`cluster/launch.py` `client_launch()` is the one client-invocation builder** for every
  mode that starts clients as processes (`RemoteCluster`, `AutoScalingCluster`, `SSHCluster`):
  it owns the shared client options and the key handoff, so a change to launched-client
  arguments goes there. It emits the options of this release, every one of them accepted by this
  release's `hs client` (a contract test pins this); there is no option floor for older clients
  (the CLI ruling, 2026-11-29). `LocalCluster` runs its clients in-process and builds no argv. In JSON
  mode, clients must be sent `DEFAULT_TEMPLATE` (never the user template) to avoid double
  expansion. Every launch mode, and a relay's site clients, tells its clients the address
  `cluster/launch.py::advertised_host` gives: `--advertise`/`server.advertise` when given (remote
  `hs cluster` modes only), or for a relay's site clients `hs relay --advertise`/`relay.advertise`
  (never `server.advertise`), else the bind address, else this host's own `HOSTNAME` for a
  wildcard (`0.0.0.0`) bind; whichever it is must be routable from clients. Of the launchers only
  `ClusterApp` and `RelayApp` read those keys; constructors take `advertise=`. A client given no
  `-H` (`hs client`, `hs submit --queue`, `QueueConfig.load()`) dials
  `core/config.py::client_host`, read when the command starts: `server.host` when a layer gives it,
  else `server.advertise`, else a specific `server.bind`, else `localhost`; no client-side default
  reads `bind` directly, and the Python API defaults stay `localhost`. A relay's site cluster
  computes the address once (`AutoScalingCluster.advertised`), and every zone's
  `relay/site.py::zone_launch` dials that, so no zone can be told another. The
  `AutoScaler` never terminates clients (they self-exit on idle) and silently ignores
  `no_confirm`/`in_memory`/`forever`/`restart`.
- **A cluster with every launched client gone and work left exits 5** (`ClusterLaunchError`).
  Launcher, `--mpi` and `--ssh` modes watch every launched process (`cluster/watch.py`
  `watch_launched`): each non-zero exit is warned about as it happens, and once all have exited, at
  least one non-zero, with work the server would otherwise wait on forever (`work_remains`), the
  server is stopped. All-zero exits keep today's wait. Under autoscaling, `autoscale.failed_launches`
  (default 3, 0 off) launched clients in a row exiting non-zero with no client of this server
  registered end the `AutoScaler` and the cluster the same way; `AutoScaler`/`AutoScalerThread`
  default to 0, so relay site fleets never stop for it.
- The autoscaler launches zone by zone through `cluster/launch.py` `LaunchActuator`, one
  `client_launch(..., expose_zone=True)` per zone: `{zone}` is replaced in launcher words only
  (never the client's `-t`), `HYPERSHELL_ZONE` is added to the launch env (never to the Open MPI
  forward list), `expose_zone` refuses SSH, and the own default zone keeps today's argv (no
  `--zone`). The relay's site cluster passes `discover_zones=False`; relay launches expose their
  zone all the same (every zone's is `relay/site.py::zone_launch`, built with `expose_zone=True`), in
  every mode.
- The autoscaler reads every zone from the group the scheduler loads from
  (`Scheduler.active_group`, else `Task.starting_group`, the scheduler's own start rule), not
  `Task.current_group()`, which is only the most recently scheduled group.
- A server autoscaling with relay sites (`hs server --autoscaling`, `cluster/topology.py`
  `AutoScalingServer`) launches nothing; it publishes. Relay identities advertise their zone,
  bounds and launched count on every heartbeat into an in-memory `SiteRegistry`; the
  `TopologyPublisher` reads zones through `demand.scheduler_group` (the same group rule, pinned by
  a test), plans with the pure `plan_sites`, and publishes a versioned topology on the dispatcher
  (`Dispatcher.topology`, one of the four remotely exposed methods): a new version only when its entries
  change, and at every check the count of checks made (`checks`, under the same version otherwise).
  Duplicates are held relay-wide: per site, the relay whose instance key (its first identity, on
  every beat) registered last holds every zone it serves, planned on its own clients alone (an older
  relay's last-advertised clients do not count against the site, so a restarted relay is planned at
  once), and every older relay there gets zero and is marked retired. A relay that has read the mark
  says `retiring` on every beat; it never holds a site or retires another, whenever it registered.
- The relay's fleets reconcile a published topology and never terminate: each is a
  `relay/site.py::SiteScaler` with one rule. It launches `target - max(basis, live)` (`live`: its
  zone's clients still running, never a count of launches) each time it learns a new basis, the count
  the server's plan rests on: a new version's `seen`, or, while `live < target` under an unchanged
  version, `live` itself once the server has finished two checks (`checks`) past a topology read that
  followed a beat reporting it. It never launches beyond the target in hand nor on its own period
  alone, so a slow server is never read as clients that left uncounted, and a counted client that
  left before the relay read the plan made with it is replaced. With no topology (none published, or
  an older server) it is the fixed fleet it always was.

## Configuration

`config` is built **once at import** (`core/config.py`) and is effectively an **immutable
per-process singleton**. Precedence: **CLI > `HYPERSHELL_*` env > local > user > system >
preload > defaults**. `hs config set` writes to disk but **does not mutate the live singleton**
— a running server won't see changes without a restart.

- `_eval` / `_env` suffixes on any key resolve via a shell command / env var (cmdkit) — used
  to keep secrets out of the TOML.
- The `HYPERSHELL_*` layer is read through `core/config_schema.py`, never split at every
  underscore: `KEYS` declares every documented key with its kind and `TABLES` how a name past a
  table is read (closed, open, zone, export). A name matches an exact key, then a key plus
  `_ENV`/`_EVAL`, then the longest table; `HYPERSHELL_SITE`, `_CONFIG_FILE`, `_PYTHONPATH` and
  `_ZONE` are process variables, not keys. Text is kept as written; whole numbers, numbers and
  booleans convert or stop every command at import with exit 3 naming the variable; durations and
  sizes stay as given for the command that reads them.
- **Every numeric setting has one range, in one table**: `SETTINGS` in `core/config_schema.py`, beside
  `KEYS`, holds each numeric key, zone key and option-only setting with its range, reason and any
  advisory limit. One parser per kind reads a value against its entry (`parse_setting`,
  `Range.parse`) and refuses it with one `SettingError` in one form; an option declares it with
  `ranged(...)` (`RangedOption`, exit 2). A value past an advisory limit runs, with one WARNING per
  setting per process (`advise`). Never type a numeric option `int`/`float` or read a numeric key
  around the table; a new numeric key or option needs its entry (`tests/test_bounded_table.py`).
- **Every numeric key is checked when the configuration loads**, for every command
  (`check_settings` in `core/config.py`): a file's or variable's value, `_env`/`_eval` resolved
  once there, is read by its range entry and pinned in the layer that gave it, so later reads need
  no check of their own. A value outside its range exits 3 with one line naming the key, the range,
  the value and its source. `hs config` still runs on a bad file value, or a file's `_env`/`_eval`
  that cannot resolve (it gives way to the default), so the file can be repaired; a bad variable
  still stops it. `ENV_VARIABLES` records the variable that set each key, so
  `blame`, `hs config which` and completion name it. **A new documented key gets its kind in `KEYS`
  and its entry in `docs/_include/config_param_ref.rst` in the same commit** —
  `tests/test_config_schema.py` fails otherwise. An empty variable for a key of `EMPTY_UNSET` is
  not given (the key's default applies); every other text key holds an empty variable as written,
  as it holds a file's `""`.
- `hs config set` writes a value by the same rule: `match_path` finds the kind of the dotted path as
  written (no letter-case folding; a path with no type of its own takes TOML's own scalars) and
  `read_value` converts the value; a numeric key's value also goes through its range, and any other
  key's integer must fit TOML's 64 bits. A value that does not convert is refused with exit 2
  (`ArgumentError`) before `update()`, so the file and its backups are left as they were.
  `update()` reads and writes the file as UTF-8 whatever the locale, as every reader decodes it.
- Sentinels: `'<auto>'` (materialize), `'<none>'` (unset). The `X or None` idiom means
  **`0` = unlimited/auto** for many numeric knobs.
- Defaults agents care about: server `port`, `bundlesize`, `bundlewait`, `evict` (≥10s),
  `attempts`, and `tls.enabled = True`. `hs client` reads `client.bundlesize` (advertised only
  when a layer above the built-in default sets it, in any form) and `client.bundlewait`;
  `hs submit` reads `submit.*`; `hs server`/`hs cluster` read `submit.bundlewait` and
  `server.bundlesize` — separate sections.

## Data layer specifics

- `data/core.py` creates the **engine and `Session` at import time** and can `sys.exit` on
  failure (`bad_config = 3`); it rebinds `config` to a DB-only namespace. SQLite uses
  `check_same_thread=False`. Prefer the `postgres-system` / `postgres-c` install extras over
  `postgres` in production (OS `libpq`/OpenSSL for security updates).
- **Task-state transition logic belongs in `Task` classmethods** in `data/model.py`
  (`next`, `select_failed`, `increment_group`, `revert_orphaned`, `revert_interrupted`,
  `cancel_all`, …), not scattered into the FSM driver files. Adding a column means touching
  the model, the relevant queries, and any dialect-variant type handling.
- **The schema-upgrade step** (`upgradedb()` → `data/upgrade.py`) runs from `initdb` (every SQLite
  start, `--initdb`, `hs initdb`) and `checkdb` (every PostgreSQL start), and brings an existing
  database up to the model in place. It only adds missing tables, columns and indexes, with two
  PostgreSQL-only exceptions: the retired `previous_id`/`next_id` `UNIQUE` constraints
  (`RETIRED_UNIQUE`) are dropped, and the `WIDENED` columns (`task.memory`) are widened by a rewrite
  of their table, with an INFO notice before the rewrite starts. On a TimescaleDB hypertable it
  widens only where TimescaleDB allows it (2.24.0 or later, or no columnstore, and no compressed
  chunk) and otherwise refuses before any statement, never toggling the columnstore. It logs each
  change at INFO (the no-op path at `trace`). A new column must be nullable or carry a
  constant `server_default`, and a new index must not be `UNIQUE`, or the step refuses to upgrade
  an existing table (`SchemaUpgradeError`). Python API callers bypass the CLI helpers and must
  call `ensuredb()` first.
- **A 0-row UPDATE or DELETE of a `task` row is not proof the row is gone or no longer qualifies.**
  Under the `timescale` provider on TimescaleDB 2.28.1 through 2.31.0 (upstream issue #10902, fixed
  in 2.32.0), an UPDATE or DELETE that waited on another transaction's row lock can match 0 rows
  although the row exists and still satisfies the statement's condition (a plain table, plain
  PostgreSQL and the other TimescaleDB releases re-check it and match 1). A new statement sees the
  other transaction's commit and matches normally. So a task-row write that another writer can
  contend checks its own matched count and, on 0, re-runs only while a fresh read says the row still
  qualifies, at most `CONTENDED_RERUNS` times, each extra attempt logged at DEBUG; at the bound it
  logs a WARNING naming the task and the path and takes a safe outcome (never a crash, a silently
  stranded task, or a write that lands without its condition). A write that matches first time is
  neither re-run nor re-checked. `Task.confirm_all`/`Task.revert_all` (per-row UPDATE by id),
  `Task.revert_staged` (the same, conditional on `completion_time IS NULL`, and its re-check asks
  the same: a row completed, cancelled or deleted meanwhile is skipped, never reverted), the
  eviction revert `Task.revert_orphaned` (conditional on the row still being in flight with the
  evicted client: a result landed meanwhile is kept, a removed row skipped), the dispatch stamp in
  `Task.next` (conditional on `schedule_time IS NULL`: a row removed, cancelled or scheduled
  meanwhile is skipped, one never stamped stays unscheduled for a later round), the Scheduler's
  retry mark in `Task.next` (conditional on the row still awaiting retry, and committed in one
  transaction with its retry row: a row cancelled, deleted or marked meanwhile is skipped with no
  retry row, one not marked at the bound stays retryable with no retry row for a later round),
  `Task.cancel_all` (per-row UPDATE by id, conditional on `completion_time IS NULL`: a row
  completed, failed or already cancelled, before or during the call, is skipped and left out of the
  ids returned; returns the ids cancelled, leaving out a row not cancelled at the bound) and
  `Task.apply_results` (re-run behind the classifying SELECT,
  `ResultOutcome.DEFERRED` at the bound, held by the Receiver) are the pattern, and so is every
  `hs update` write: `Task.update` (the legacy form, by id), `Task.update_selected`/
  `Task.delete_selected` (`--limit`: by id under the user's filter, a row no longer matching
  skipped) and `Task.update_matching`/`Task.delete_matching` (no `--limit`: one set-based statement;
  on PostgreSQL the UPDATE returns the ids it wrote and one residual read of the filter finds the
  rows it missed, each then written by id under the filter, the one check made after a first-attempt
  match, since a set-based statement has one count for all its rows; SQLite's write lock leaves
  nothing to miss). Every `hs update` write is all-or-nothing at the bound: the one transaction is
  rolled back and `Task.Contended` raised (logged, exit 5). The conditional
  writes (`revert_staged`, the eviction revert, the dispatch stamp, the retry mark) skip a row gone
  or no longer qualifying and never raise on it; `Task.confirm_all` (strict, the default),
  `Task.cancel_all` (conditional on `completion_time IS NULL`, still strict), `Task.revert_all` and
  `Task.update` still raise `StaleDataError` on a gone row, by design. Never use
  `bulk_update_mappings` or an ORM flush for such a write: they assert the total and raise
  `StaleDataError`.

## Testing

- `tests/conftest.py`: `isolate_environment()` runs at **import time** and an **autouse
  `clean_env` fixture** re-runs it for **every** test — it blanks `HYPERSHELL_CONFIG_FILE`
  and binds `HYPERSHELL_SERVER_PORT` to a `free_port()`. The **`temp_site`** fixture only
  creates the temp dir and sets `HYPERSHELL_SITE`, `HYPERSHELL_DATABASE_FILE`,
  `HYPERSHELL_LOGGING_LEVEL=DEBUG` (env isolation is *not* its job). Use `temp_site` for
  anything touching config or the DB.
- `tests/__init__.py` helpers: `main(argv)` → `(returncode, stdout, stderr)`;
  `main_lines(argv)` → stripped-line lists; `assert_output(pattern, output, count=, groups=)`
  for regex line-counting; `create_taskfile_echo(temp_site, count, tags=)`.
- **Only `@mark.unit` and `@mark.integration` are real markers** under `--strict-markers`.
  `parameterize` is a non-functional placeholder — use pytest's built-in `@mark.parametrize`.
  Always tag new tests `unit` or `integration`. Integration tests shell out to the installed
  CLI, so they need `uv sync` first. `client.py` has no dedicated test file — its coverage is
  indirect (be extra careful editing it).

## Packaging & release

- CI matrix (`.github/workflows/tests.yml`) runs `pytest` on Python 3.11–3.14.
- `pyproject.toml` ships **three mutually-exclusive postgres extras** (`postgres`,
  `postgres-system`, `postgres-c`). **Dependency floors are pinned low for EPEL/RHEL parity —
  do not raise them casually.** There is a `greenlet` constraint for Python 3.14 wheels.
- The wheel ships `share/` (bash+zsh completions, man pages) via
  `[tool.hatch.build.targets.wheel.shared-data]`; a CI metadata job asserts those paths — keep
  `share/` and the CI list in lockstep.
- `README.rst` must pass `twine check --strict` (no `raw::` directive) or PyPI publish 400s.
- Homebrew: the tap `hypershell/homebrew-tap` carries `hypershell` (latest stable series) and the
  keg-only `hypershell@X.Y` formulas (previous stable, pre-release), each built from the PyPI sdist
  with bottles on the matching GitHub release. `hs-release` bumps the series' formula after the
  version is on PyPI, following the tap's README; the bottle upload and the tap push each need the
  maintainer's go, every release.

## Docs

reStructuredText + Sphinx (Furo theme). Conventions: `.. _anchor:` + `:ref:`, `===`/`---`/`^^^`
underlines (must be ≥ title length), `-------------------` section rules, `|br|`, `*HyperShell*`
italics, first-person-plural voice. CLI help text is generated into `docs/_include/*.rst` — a
CLI change updates those. Build with `uv run --python 3.12 --group docs sphinx-build -W
--keep-going -q -E -b html docs docs/_build/html`. The build must produce no warnings: CI's `docs`
job runs the same command and fails on any warning, and the published site builds from `develop`.
A page reached only by direct link, not by the navigation, carries `:orphan:`.

The published site builds from `develop`, ahead of the stable release, so every page says what is
new. Behaviour the stable line lacks carries `.. versionadded:: X.Y.0`; behaviour that differs
carries `.. versionchanged:: X.Y.0` with one short clause. The body links the pull request
(`:pr:`NN``), or the commit (`:commit:`abc1234``) for a change that landed without one. Place a marker at the narrowest accurate scope: under the title of a wholly new page,
under a section heading, or directly after the option or `autofunction` it qualifies. Generated help
snippets are never hand-marked: the marker goes beside the `.. include::`. A marker written during a
cycle has no PR number yet; `hs-release` adds it. Markers are never removed. A change's
user-facing note travels in its PR's squash commit body, not in a docs file. At each pre-release
or full release, `hs-release` drafts the GitHub release notes from `git log`, and refreshes the
"What's new" admonition on `docs/index.rst`: its highlights and its links to the current
release-notes posts on hypershell.org.

Current docs, notes, seeds and PRs name only the top-level commands: `hs list`, `hs info`,
`hs wait`, `hs run`, `hs update`. The `hs task …` subcommands stay in the code for backwards
compatibility until v3, but are never referenced.

## High-risk files & footguns (quick reference)

- **`data/model.py`** — highest blast radius. A dropped `CANCEL_STATUS` filter or a missing
  `completion_time` silently double-runs or resurrects tasks; one retry per failed row rests on
  the single Scheduler plus the `retried` filter, with each retry mark committing with its retry
  row, not on the schema (`previous_id`/`next_id` are not unique, except in pre-2.9 SQLite
  databases); a contended `task`-row UPDATE or DELETE can match 0 rows on a TimescaleDB 2.28.1
  through 2.31.0 hypertable, so a new task-row write follows the `CONTENDED_RERUNS` rule in *Data
  layer specifics*, through `Task.__write_rows` and its conditions (the user's filter among them).
- **`server.py`** — Scheduler FSM, HeartMonitor (Issue-#29 re-registration branch, `evict_after≥10`),
  and shutdown/sentinel ordering.
- **`client.py`** — FSMs, process-global resource counters under `executor_lock`, sticky
  `RECEIVED`, shutdown order — and no dedicated test file.
- **`core/queue.py` + `core/codec.py` + `core/tls.py`** — the RPC envelope's codec sits under every
  queue message (closed vocabulary; never unpickle a peer's bytes); `SecureConnection` and
  `_PlainConnection` framing must stay byte-compatible with `multiprocessing.connection`; per-process TLS context
  install; no mTLS; keep the post-handshake fingerprint check.
- **`core/fsm.py|thread.py|signal.py`** — load-bearing, untested; the vestigial `__should_halt`
  flag and sticky global `RECEIVED` are subtle.
- **`cluster/launch.py|remote.py|ssh.py`** — every launched client is built by
  `client_launch()`; the key goes in the environment or on ssh's stdin, never in argv; fresh
  auth token; the advertised address (`advertised_host`) routable from clients; autoscaler never
  terminates clients; every client gone with work left exits 5 (`cluster/watch.py`,
  `autoscale.failed_launches`, off for relay fleets).
- `submit.py` queue-mode checks `-t/--tag` (a group that is not an integer exits 2) but does not
  apply it (leaves `group=None`) — asymmetric vs DB mode; tag/attribute resolution actually happens
  in `Task.new`. A line is split (`split_task_line`: a line starting with `#` is a comment, the
  `# HYPERSHELL:` marker is found anywhere, no other `#` is cut) before `--template` expands it.
- **`relay/`** — **one relay per process**: `core/config.py` swaps the whole `[database]` section
  for the relay's private SQLite file **at import** (`RELAY_PROCESS`), before `data/core.py` builds
  the engine, so `RelayApp` re-executes the interpreter when started after import or with another
  `--database`, handing the new process its own program in `_HYPERSHELL_RELAY_PROGRAM` (beside
  `_HYPERSHELL_RELAY_REEXEC`, popped before any launch); never rebind the engine after import.
  `relay_task`/`relay_result` are **relay-only tables** on their own `MetaData` (never `Entity`, or `upgrade_schema` would create them in every
  primary). **Nothing in the relay dials its own relay-local server in-process** (the upstream TLS
  trust is process-wide; the local listener keeps its own context), and tests run the upstream
  server and each relay as separate processes. Site clients are launched only through
  `client_launch()` (every zone's via `relay/site.py::zone_launch`, the first zone's set as the
  `AutoScalingCluster`'s launch), every one naming `RelayApp.client_exe` (`--remote-exe`, else
  `relay.remote_exe`, else the relay's own program), behind `fence_site`, which keeps the upstream
  key off every site command line and environment and removes every relay variable
  (`is_fenced()`: recognised by the matcher). Its signal handling is the carve-out under *Signals*.

## Working on this codebase as an agent

- **Use the factory for non-trivial work.** A feature/fix/refactor flows through the `.agents/`
  spec-driven lifecycle — `/hs-feature` (shape `GOAL.md`, or promote an
  `issues/{slug}.md`) → `/hs-plan` (research +
  `PLAN.md`/`TECH.md`) → `/hs-build` (execute phases) → `/hs-review` (blind, externally-verified
  QA) → `/hs-publish` (squash PR to `develop`), each on a `feature/`|`fix/` branch with artifacts
  committed under `spec/{slug}/`. `.agents/factory/methodology.md` is the *why*;
  `.agents/factory/invariants.md` is the curated footgun checklist derived from this file (kept in
  lockstep — if it drifts, this file wins). Ceremony scales to appetite: a one-sentence change may
  skip the lifecycle entirely. Each lifecycle skill also ends with a **silence-by-default meta-note**
  that logs *harness* friction (not code issues) to `spec/{slug}/META.md`; `/hs-publish` surfaces
  substantial notes in the PR; and the human-gated **`/hs-harness`** (meta/maintenance, **not** a
  lifecycle step) applies those fixes back to `.agents/`, logging each in `factory/harness-log.md` —
  and never weakens a non-negotiable gate on a finding's say-so.
- **Retire what shipped with `/hs-roadmap`** (operational, **not** a lifecycle step): run it between
  releases. It finds every `issues/{slug}.md` carrying `status: adopted:{slug}`, confirms the cycle
  actually reached `develop` (`git ls-tree develop -- spec/{slug}`, because the marker only proves a
  cycle *started*), and after a human-gated preview deletes the seed and its `ROADMAP.md` entry —
  then repairs the drift the removal leaves: discharged `Depends on:` prerequisites, dangling
  cross-references, stale figures in surviving seeds, and markers left by abandoned branches. It is
  deliberately **not** folded into `/hs-publish`: retirement writes outside `spec/`, which is exactly
  what publish's staleness gate exists to notice. In the security lane it moves entries and never
  deletes.
- **Cut releases with `/hs-release`** (also operational, **not** a lifecycle step): it bumps the
  single version source, rebuilds man pages, runs the CI-mirror gate (incl. `twine check --strict`),
  signs a tag, and publishes — in one of three modes (`patch` off `master`, `pre-release` off
  `develop`, `full-release` promoting `develop` → `master`) — rehearsed in a `git worktree` dry-run
  and gated on an explicit human OK before any irreversible push. It fills the gap `/hs-publish` leaves.
- **Verify by driving the CLI, not just tests.** After a change, exercise the real flow in a
  throwaway site: e.g. `.agents/factory/bin/temp_site.sh sh -c "seq 100 | uv run hsx -t 'echo {}'
  -N4 && uv run hs list"` — the wrapper mirrors the pytest `temp_site` fixture's env isolation so
  nothing touches your real database. The concurrency and DB behavior are where bugs hide, and
  integration tests need the installed CLI anyway.
- **Put logic where it belongs:** task state/query logic → `Task` classmethods; never
  hand-roll state predicates in FSM code. Reuse `cmdkit.app.exit_status` constants for return
  codes — don't invent integer literals. New subcommand = a cmdkit `App`
  (`interface` + `run()` + `exceptions = {**get_shared_exception_mapping(__name__)}`) imported
  and registered in `__init__.py`'s `commands` dict (+ `APP_HELP`, and `DISTRIBUTED_ROLES` in
  `core/logging.py` if it writes its own log).
- **Import-time side effects are real:** importing `hypershell` runs `core.sys`
  (`HYPERSHELL_PYTHONPATH`), builds the config singleton, and creates the DB engine — several
  of these can `sys.exit(3)`. Keep `import hypershell.core.sys` first in `__init__.py`.
- **Prefer idiomatic, concise Python** (the maintainer refactors toward it), but verify real
  equivalence — e.g. `dict.get(k, default)` evaluates `default` eagerly.
- **Comments are declarative statements, not spec pointers.** Write each comment/docstring as a
  capitalized statement of the invariant or the *why* (`# Reserved id, exempt from gating.`) — not a
  lowercase fragment and not a `label:`-prefixed form. **Never embed feature-scoped spec ids** (`R#`,
  `P#`) in source: they restart per feature, live in `spec/{slug}/`, and collide across branches, so a
  reader of the merged tree can't tell what `R7` means. Requirement provenance lives in the commit, the
  PR, and the retained `spec/{slug}/` (the traceability chain in `.agents/factory/methodology.md`).
  Referencing *stable* things is fine — real symbols (`CANCEL_STATUS`), documented invariants, the
  `exit_status` ranges.
- **Parallelizing agent work:** the subsystems safe to touch independently are the leaf apps in
  `task.py`, docs, and tests. The coupled core — `data/model.py`, `server.py`, `client.py`,
  `core/queue.py|fsm.py|thread.py|signal.py` — shares the invariants above and should be
  changed with a single coherent view; parallel edits there conflict on *contracts*, not just
  lines. When in doubt, fan out to read/understand and serialize the edit.
- **This file is the map, but it drifts.** For a deep change, re-verify the specific invariant
  against the source before relying on it, and update this file when the code moves.
