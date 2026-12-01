# HyperShell Roadmap

HyperShell is a distributed, high-throughput many-task engine for HPC and embarrassingly parallel
workloads: you give it a flat list of shell commands, a server pulls pending tasks from a SQL
database and pushes bundles over an encrypted TCP queue to elastic clients that spawn subprocesses
and return results. This document records the work still intended — the fidelity fixes that make the
engine trustworthy at scale, and the features that extend what it can schedule and where it can
store state.

This is a **forward-looking index, not an implementation plan.** Each entry states a problem and the
intention behind solving it; the *how* belongs to `/hs-plan`. As-built architecture and the
load-bearing invariants live in [`AGENTS.md`](AGENTS.md), which stays ground truth.

Each entry's **Seed** points at an [`issues/{slug}.md`](issues/) file carrying the evidence in
enough detail that a future session does not have to re-derive it. Those are **candidates, not
contracts**: `/hs-feature` promotes one into `spec/{slug}/GOAL.md`, and that promotion is where a
human negotiates appetite, non-goals, and the R-IDs `hs-review` will grade. The `status:` field on
each issue is the guard — `unshaped` (raw deferral), `shaped` (negotiated, not yet accepted into a
cycle), `adopted:{slug}` (promoted, and retired from this index by `/hs-roadmap` once the cycle lands
on `develop`). Two further values close a deferral **without** shipping — `declined` and
`accepted-behaviour` — and those are listed under *Settled questions* below rather than as cycles.
See the deferral table in [`AGENTS.md`](AGENTS.md) for which lane a deferral belongs in.

**Order is deliberate.** Correctness and fidelity work comes first, because several items are
prerequisites the feature cycles depend on rather than merely being urgent — those dependencies are
named in each entry. Horizons are indicative; the stated dependencies are the hard constraints.

**Downstream: what `hypershell/hypershell-nextflow` waits on** (its board message of 2026-11-29).
The plugin follows published releases, so each line below is a milestone to announce on the board
(a `status`) when a release carrying it reaches PyPI. Entries that matter to it say so in their Refs.

| Plugin work | Waits on | Planned |
|---|---|---|
| Part II: `drain-on-sigusr1`, `upstream-conditional-cancel` | `autoscaling-cluster-ignores-usr1`, `cancel-all-conditional` (landed, #132) | 2.9.1, right after 2.10.0a1 (maintainer, 2026-11-29) |
| Its 2.10 cycle (same minor on client and server) | `client-server-version-alignment` | 2.10.0, after 2.9.1 |
| Part III | `evicted-client-fencing-and-cancel-reach`, `process-group-signal-teardown`, `submitter-lease`, `per-task-retry-opt-out`, `client-takes-unstartable-work` | 2.10.0 alphas |
| Per-zone launch failures (DESIGN item 8) | `zone-failed-launches` | 2.10.0 |
| Part IV: `exact-start-times`, `attached-pickup-latency`, `bridge-over-public-api`, `gpu-binding` | `event-system`, `programmatic-interface`, `accelerator-resources` | unscheduled |
| A bench rerun | `server-per-task-statement-overhead` | 2.9.x |

**Target** names the release an entry is planned for (the maintainer's ruling, 2026-11-21), and its
seed carries the same value as `target:` in its frontmatter. `2.9.0` is work to land before the
2.9.0 release; `2.9.x` a 2.9 patch release; `2.10.0` the next minor, developed as `2.10.0aN` alphas;
`2.8.x` a patch on the 2.8 line; a combination such as `2.9.x, 2.8.x` a fix that is also backported;
and `unscheduled` an idea no release is planned for (Part V). An interface change (a new option or
configuration key, refusing input accepted today, a changed default or changed output) goes to a
minor release; an interface-neutral fix goes to a patch.

Some seeds cite a maintainer-local record under `.local/`: `IMPROVEMENTS.md`, for the GNU Parallel
comparison's finding ids (H\*, M\*, L\*). That directory is gitignored: the named review and the
ids are stable, the path is not resolvable from a clone.

---

# Part I — Task fidelity

Findings from a comparative review against GNU Parallel (2026-08), which looked specifically for
failure modes dangerous to task fidelity. Triaged rather than adopted wholesale: some items are
answered by feature work further down this file, two were judged not to be defects at all, and one
was declined (see *Settled questions*).

## Unguarded task start kills the executor and poisons the task

An `OSError` while opening capture files or spawning the subprocess propagates out of the FSM and
ends the executor thread: declared resources are never released, the task stays in-flight until a
revert re-runs it into the same crash, and the client degrades executor-by-executor in silence.
Template and resource errors are already handled gracefully in the same file — spawn failure just
never got the same treatment.

*Target: 2.10.0 · Horizon: near-term · Depends on: — · Refs: —*
**Seed:** [`issues/task-start-spawn-guard.md`](issues/task-start-spawn-guard.md)

## No process-group ownership; SIGTERM and Ctrl-C tear down without cleanup

The kill escalation ladder is well built but targets only the `sh` wrapper, so walltime does not
actually bound node usage for any task that is a pipeline or backgrounds children. Meanwhile a plain
`kill` — what Slurm epilogues and most supervisors send — hits Python's default disposition, and
`KeyboardInterrupt` slips past the `except Exception` cleanup idiom. The result is orphaned compute
on every node plus guaranteed duplicate re-execution on restart. The two must be fixed together:
Ctrl-C currently kills tasks only *because* they share the client's process group.

*Target: 2.10.0 · Horizon: near-term · Depends on: — · Refs: `hypershell/hypershell-nextflow` Part III*
**Seed:** [`issues/process-group-signal-teardown.md`](issues/process-group-signal-teardown.md)

## Transient coordinator failures should degrade to retry, not process death

A database lock, a server restart, or a network blip is currently fatal — and takes in-flight
results with it. SQLite runs on library defaults with no WAL, no busy timeout, and no retry, so a
routine `database is locked` under submit-while-running kills the server mid-run; clients have no
reconnect path at all, so one coordinator blip terminates the whole fleet; and completed-but-uncommitted
results die with whichever process was holding them. One invariant covers all three: **a transient
failure of the coordinator path degrades to retry-with-backoff, never to process death and never to
lost results.** Clients park unsent results and redeliver on reconnect, which closes the ack window
rather than documenting it as a hazard. The end goal is that any node (server, client or relay) can
be bounced without bringing the system down and recovers gracefully, behind one retry/backoff
mechanism; not before SC26.

*Target: 2.10.0 · Horizon: after SC26 · Depends on: — · Refs: relay built the first instance of this
machinery (#82: `core/reconnect.py`, the relay's upstream link); lift it into the shared mechanism
here; shares the `data/core.py` provider seam with turso*
**Seed:** [`issues/coordinator-resilience-retry-backoff.md`](issues/coordinator-resilience-retry-backoff.md)

## A client cut off partway through connecting hangs until evicted

A client opens several queue connections as it starts. When the server accepts some and drops a
later one, the thread that lost its connection dies with `EOFError`, but the client process keeps
running and holds its confirmed tasks until the server evicts it (600 s by default). The client
should exit promptly and non-zero so its tasks are recovered, or retry the connection within a
bound. Seen at the open-file limit, where the server refuses new connections, with the same client
behaviour on `b819de6`.

*Target: 2.9.x · Horizon: near-term · Depends on: — · Refs: coordinator resilience (a reconnect path
may subsume it); `spec/zone-queue-primitive/` (review cycle 2, C3)*
**Seed:** [`issues/client-partial-connect-hang.md`](issues/client-partial-connect-hang.md)

## Ingest robustness: all-or-nothing submission, no length awareness

One undecodable byte aborts a whole task file, and one malformed tag raises out of the loader after
part of the input is already submitted — leaving a partial, unlabelled submission with no per-line
diagnosis. Since `submit-input-checks` (#118), input read in full (a named file, or anything
`hs submit` takes with a database) is checked before anything is inserted, so the partial
submission remains where input is streamed, as into `hs cluster` or `hs server`. A line too long to
ever spawn is not caught until some node tries it.

*Target: 2.10.0 · Horizon: near-term · Depends on: sequence after the `#`-truncation fix (same path;
cleared: it landed in `submit-input-checks`, #118) · Refs: —*
**Seed:** [`issues/ingest-robustness.md`](issues/ingest-robustness.md)

## Client I/O hygiene

Five small independent defects in the task-output path: binary captured output crashes retrieval on
a `UnicodeDecodeError` though the file itself is byte-faithful; a full disk truncates output while
the task records success; tasks inherit the client's stdin and race fd 0; concurrent crash logs
overwrite each other; and an uncalled transport in `core/remote.py` drops tail output and busy-spins.

*Target: 2.10.0 · Horizon: near-term · Depends on: — · Refs: —*
**Seed:** [`issues/client-io-hygiene.md`](issues/client-io-hygiene.md)

## Templating and remote-env contract

`{}` splices arguments unquoted into a `shell=True` line, with no safe alternative — the `eval`
forms stay by design, but a quoted token should exist and the contract should be stated. Separately
`compile_env` builds environment assignments without shell quoting, so a value containing a space or
`$` corrupts the remote launch line, and there is no dry run to preview what would actually execute.

*Target: 2.10.0 · Horizon: mid-term · Depends on: — · Refs: its quoted token (R1) is a prerequisite
of client-side sandboxing (Part IV)*
**Seed:** [`issues/templating-and-remote-env-contract.md`](issues/templating-and-remote-env-contract.md)

## A restarted run stops before a pending retry

`--restart` into a database whose only unfinished work is a retryable failure stops at START,
because the "anything left?" check counts only incomplete rows. The retry is never made and the run
exits 0. LOAD now holds a run open for a pending retry; START does not. Pre-existing, and found by
the review of the group-advance fix.

*Target: 2.9.x · Horizon: near-term · Depends on: — · Refs: `spec/group-advance-retry-gate/` (review
P1)*
**Seed:** [`issues/restart-pending-retry.md`](issues/restart-pending-retry.md)

## Eager mode can bundle the same retry twice

With eager retries and room left in the bundle, `Task.next` lists each new retry row twice: it
creates the retry, then tops the bundle up with unscheduled rows, and the fresh retry is one of
them. A client may receive the same task twice in one bundle. Whether it then runs twice is
untested; the seed asks for that test first.

*Target: 2.9.x · Horizon: near-term · Depends on: — · Refs: `spec/group-advance-retry-gate/`*
**Seed:** [`issues/eager-retry-double-bundle.md`](issues/eager-retry-double-bundle.md)

## A client that times out during a pause in a stream leaves a late line unrun

A run fed by a stream now keeps scheduling until its input ends. A client whose `-T` is shorter
than a pause in that input exits 0 during the pause, and the next line is staged for a client that
never comes: `(echo 'echo a'; sleep 8; echo 'echo b') | hsx -N1 -T 3` prints `a` and then waits with
`echo b` staged. Launcher modes keep waiting by design on all-zero exits; autoscaling relaunches and
is not affected. Before `task-input-fidelity` the same run dropped the line silently. Scheduled after
the agreed pre-2.9.0 list.

*Target: 2.9.x · Horizon: near-term · Depends on: `task-input-fidelity` (landed, #110) · Refs:
`spec/task-input-fidelity/` (GOAL Clarifications, plan-gate ruling 3)*
**Seed:** [`issues/stream-pause-client-timeout.md`](issues/stream-pause-client-timeout.md) · *status: unshaped*

## With `-b N>1`, a line read before a pause waits for the next one

The database committer checks `--bundlewait` only when a task arrives, so with a bundle size above
one, a line read just before a pause in a stream stays uncommitted until the next line or the end of
the input. It is committed and run eventually, so no stop depends on it. Pre-existing, also in
`hs submit`, and found by the plan of `task-input-fidelity`.

*Target: 2.9.x · Horizon: near-term · Depends on: — · Refs:
`spec/task-input-fidelity/research/02-stream-stop.md`*
**Seed:** [`issues/stream-bundlewait-commit-wait.md`](issues/stream-bundlewait-commit-wait.md) · *status: unshaped*

## No test pins the re-count before a quiet stop when a failed group ends a stream run

When the input has ended and a failed group holds no task in another group, the scheduler counts the
remaining tasks once more before it stops quietly, so a row another writer commits in that instant
is still scheduled or halts the run. The behaviour is right, but removing the re-count passes every
test. A deterministic interleaving test should pin it. Filed after `task-input-fidelity` (#110).

*Target: 2.9.x · Horizon: near-term, small · Depends on: — · Refs: `spec/task-input-fidelity/`
(REVIEW cycle 3, N1)*
**Seed:** [`issues/stream-failed-group-recount-test.md`](issues/stream-failed-group-recount-test.md) · *status: unshaped*

## `hs server --forever --no-db` exits once its only relay drains

An in-memory server started with `--forever` should keep serving until signalled, but with one relay
it exits 0 once that relay has drained; the same run on a database stays up. Found by the plan of
`relay-advertise`; not yet narrowed to a cause.

*Target: 2.9.x · Horizon: near-term, small · Depends on: — · Refs: `spec/relay-advertise/`*
**Seed:** [`issues/forever-nodb-server-exits-when-relay-drains.md`](issues/forever-nodb-server-exits-when-relay-drains.md) · *status: unshaped*

## SIGUSR1 stops an autoscaling cluster's or server's scheduling but not the process

After SIGUSR1, an autoscaling `hs cluster` stops scheduling and its clients drain and disconnect, but
the process stays up until SIGTERM: it waits on the autoscaler, which never looks at the signal. A
program that owns such a cluster cannot ask it to drain, so it terminates it, killing any client
still connected (the client's Slurm job ends `FAILED`). `hs server --autoscaling` with relay sites
has the same shape: it waits on its topology publisher, which never looks at the signal either.

*Target: 2.9.x · Horizon: right after 2.10.0a1, released as 2.9.1 (maintainer, 2026-11-29) ·
Depends on: — · Refs: `hypershell/hypershell-nextflow` (`DESIGN.md` item 6; its Part II waits on a
release carrying this)*
**Seed:** [`issues/autoscaling-cluster-ignores-usr1.md`](issues/autoscaling-cluster-ignores-usr1.md) · *status: adopted:autoscaling-cluster-ignores-usr1*

## SIGUSR1 does not drain a cluster while its task input is still open, and is slow after an idle period

`hs cluster` reads stdin by default; while that input stays open, SIGUSR1 stops scheduling but the
server waits on its submitter, so clients are never told to shut down and the process stays up until
terminated. And on a non-autoscaling cluster that has been idle, SIGUSR1 is read only at the end of
the scheduler's back-off, up to `server.poll` (30 s) late. Pre-existing, and found by
`autoscaling-cluster-ignores-usr1`'s review, which fixes the back-off delay for autoscaling only.

*Target: 2.9.x · Horizon: near-term, small · Depends on: `autoscaling-cluster-ignores-usr1` · Refs:
`spec/autoscaling-cluster-ignores-usr1/` (REVIEW cycles 2 and 3)*
**Seed:** [`issues/sigusr1-drain-open-stdin.md`](issues/sigusr1-drain-open-stdin.md) · *status: unshaped*

## A SIGHUP after SIGUSR1 or SIGUSR2 erases the drain request

The signal handler keeps one global, so a SIGHUP replaces a pending SIGUSR1 or SIGUSR2, and log
rotation then clears it, against the rule that a drain signal is never reset. Code that reads the
raw flag after a drain began would stop seeing it. Pre-existing; no end-to-end effect reproduced yet.

*Target: 2.9.x · Horizon: near-term, small · Depends on: — · Refs: `core/signal.py`,
`core/logging.py`; `spec/autoscaling-cluster-ignores-usr1/` (REVIEW cycle 3)*
**Seed:** [`issues/sighup-overwrites-drain-signal.md`](issues/sighup-overwrites-drain-signal.md) · *status: unshaped*

## A relay keeps launching site clients after its server starts to drain

An autoscaling server that receives SIGUSR1 publishes no new targets, but its relays are never told
it is draining: a relay that reads a target raised just before the signal can still launch, and its
starting client is then ended when the relay is retired or finishes. 2.9.1 accepts the idle-relay
case as a known gap; closing it needs the relay to learn of the drain.

*Target: 2.10.0 · Horizon: near-term, big · Depends on: `autoscaling-cluster-ignores-usr1`;
coordinate with `client-server-version-alignment` · Refs: `spec/autoscaling-cluster-ignores-usr1/`
(GOAL C1, REVIEW cycle 5)*
**Seed:** [`issues/relay-learns-server-drain.md`](issues/relay-learns-server-drain.md) · *status: unshaped*

## A relay with no launcher exits when its client program is missing

Started directly, a site client whose program does not exist raises in the site scaler, and the
relay logs CRITICAL and exits instead of counting a failed launch and serving its other zones.
`relay-client-exe-deprecated-name` removes the trigger it found, but an explicit `--remote-exe`
naming a missing program still ends the relay.

*Target: 2.9.x · Horizon: near-term, small · Depends on: — (`relay-client-exe-deprecated-name` landed, #121) · Refs:
`relay/site.py`, `cluster/remote.py` (direct launches)*
**Seed:** [`issues/relay-direct-launch-missing-program.md`](issues/relay-direct-launch-missing-program.md) · *status: unshaped*

## `hs cluster` and `hs relay` ignore the `_env` and `_eval` forms of `advertise`

Both read `advertise` with a plain `.get`, so a configuration giving `advertise_env` or
`advertise_eval` is silently dropped, and launched clients are told the bind-rule address. The fix
reads every form, through the same lookup the client-side host rule uses.

*Target: 2.9.x · Horizon: near-term, small · Depends on: — (`client-host-default-from-bind` landed, #122;
share its lookup) · Refs: `cluster/__init__.py` and `relay/__init__.py` (`advertise_host`)*
**Seed:** [`issues/advertise-env-forms-ignored.md`](issues/advertise-env-forms-ignored.md) · *status: unshaped*

## An empty `logging.style` makes every command exit 3 until the file is hand-edited

`hs config set logging.style ''` writes an empty style, after which every command, `hs config` included, exits 3, so the only way out is to edit the file by hand. Either refuse an empty or unknown style in `hs config set` (it takes a fixed word), or let `hs config` itself start with a bad logging style so the user can fix it.

*Target: 2.9.x · Horizon: near-term, small · Depends on: — · Refs: `spec/config-set-and-unread/GOAL.md` (Non-goals)*
**Seed:** [`issues/config-empty-logging-style.md`](issues/config-empty-logging-style.md) · *status: unshaped*

## A local `hs cluster`'s in-process client ignores `client.heartrate`

Under a local `hs cluster`, the in-process client uses the built-in heartrate rather than `client.heartrate`; the reference names only `hs client` as the key's reader. Pass the configured heartrate to the local cluster's client, or document that it applies only to launched clients.

*Target: 2.9.x · Horizon: near-term, small · Depends on: — · Refs: `spec/config-set-and-unread/GOAL.md` (Non-goals)*
**Seed:** [`issues/cluster-local-client-heartrate.md`](issues/cluster-local-client-heartrate.md) · *status: unshaped*

## The `--eager` help says "greater than one" where it means zero

The `--eager` help text describes the retry condition as attempts "greater than one"; the behaviour turns on a retry count above zero. Correct the help text and its docs snippet.

*Target: 2.9.x · Horizon: near-term, small · Depends on: — · Refs: `spec/config-set-and-unread/research/`*
**Seed:** [`issues/eager-help-wording.md`](issues/eager-help-wording.md) · *status: unshaped*

## An empty task file never finishes

`hsx` given an empty task file on an empty database never exits: the server logs `Empty database -
waiting for initial tasks` and waits for tasks that cannot arrive. The stop branch of
`Scheduler.load_bundle` needs at least one task in the database, so a run that submits none on an
empty database never reaches FINAL. The same holds before and after
`group-advance-strands-lower-group`. Pre-existing, and found by that cycle's review.

*Target: 2.9.x · Horizon: near-term · Depends on: — · Refs:
`spec/group-advance-strands-lower-group/` (REVIEW cycle 1)*
**Seed:** [`issues/empty-task-file-hangs.md`](issues/empty-task-file-hangs.md) · *status: unshaped*

## A "database is locked" error while a task file is read hangs the run

On SQLite, when another connection holds the database locked while `hsx` or `hs cluster` submits a
task file, the submitter's committer dies with `database is locked` and the run waits until it is
killed. The loader then blocks on its full queue, so the server never gets past waiting for the
submitter, and nothing passes the committer's error on to the exit status. The same holds before
and after `group-advance-strands-lower-group`. Pre-existing, and found by that cycle's review.

*Target: 2.9.x · Horizon: near-term · Depends on: — · Refs:
`spec/group-advance-strands-lower-group/` (REVIEW cycle 2)*
**Seed:** [`issues/database-locked-during-ingest-hangs.md`](issues/database-locked-during-ingest-hangs.md) · *status: unshaped*

## On a fresh SQLite site, the Python API's `run_local` fails and then hangs

The commands create the schema before they submit; `run_local` and `LocalCluster` do not. On a
site whose SQLite database was never initialized, the submitter's committer dies on its first
insert with `no such table: task`, no task runs, and the run hangs as in the entry above:
`run_local` never returns, and `stop()` blocks on the submitter's full queue. Confirmed by a probe
on `develop`. Pre-existing; found by `update-client-retry` at plan time.

*Target: 2.9.x · Horizon: near-term, small · Depends on: — · Refs: same committer death as
`issues/database-locked-during-ingest-hangs.md`*
**Seed:** [`issues/run-local-fresh-sqlite.md`](issues/run-local-fresh-sqlite.md) · *status: unshaped*

## The legacy single-task tag edit can lose a concurrent tag change

`hs update ID tag KEY:VALUE` reads the task's tags and writes back the merge, so a tag change
committed in between is overwritten, on every database. The filtered form writes tag changes in one
statement. Pre-existing; out of scope for `hs-update-contended-writes` (#111).

*Target: 2.9.x · Horizon: near-term, small · Depends on: — · Refs:
`spec/hs-update-contended-writes/` (Non-goals)*
**Seed:** [`issues/update-legacy-tag-lost-write.md`](issues/update-legacy-tag-lost-write.md) · *status: unshaped*

## An unrecognized configuration key is silently ignored

A misspelled key in a configuration file (`[server] attempt = 3`) or a `HYPERSHELL_*` variable that
names no key loads without a word, and the command runs with the default. Since #113 the schema
declares every key and how each table reads names past it, so an unknown key under a closed table
can warn, naming its file and the closest declared key, and otherwise be ignored as today. Open
tables, `[export]`, zone tables and the `_env`/`_eval` forms are exempt. A warning is patch-safe; a
strict mode that refuses unknown keys would be a 2.10.0 interface change.

*Target: 2.9.x · Horizon: near-term, small · Depends on: — · Refs:
`src/hypershell/core/config_schema.py` (`KEYS`, `TABLES`); `spec/bounded-inputs/` (#125) for values*
**Seed:** [`issues/config-unknown-key-warning.md`](issues/config-unknown-key-warning.md) · *status: unshaped*

## A directive in a single quoted command argument is refused

`hs submit "echo e # HYPERSHELL: group:4"` exits 5: the arguments are joined with `quote_arg`, which
wraps the whole command in quotes, and the closing quote is read as part of the last tag. A directive
given that way should be read as from a task file. Pre-existing; found by `input-directive-fields`'
research.

*Target: 2.9.x · Horizon: near-term, small · Depends on: — (`input-directive-fields` cleared, #128) · Refs: `submit.py`
(`quote_arg`, `direct_args`), `data/model.py` (`split_argline`)*
**Seed:** [`issues/submit-args-quote-directive.md`](issues/submit-args-quote-directive.md) · *status: unshaped*

## The queue-server hand-back test fails once with "handle is closed"

`test_handback_over_a_queue_server_requeues_only_the_relays_assignments` failed once on CI (Python
3.11): the relay's first work request found its proxy connection already closed. The same commit
passed elsewhere. Make the test reliable, or find the window in which a client's connection closes
between `connect()` and its first request.

*Target: 2.9.x · Horizon: near-term, small · Depends on: — · Refs: `tests/test_topology_server.py`,
`core/queue.py` (`SecureConnection`)*
**Seed:** [`issues/handback-test-closed-handle.md`](issues/handback-test-closed-handle.md) · *status: unshaped*

## The serial test suite outgrows the CI time limit

The `tests` job runs the whole suite serially on each of four Python versions. It took under 45
minutes before `bounded-inputs`, and since `update-typed-columns` it takes 45 to 60, with Python 3.13
hitting the 60-minute limit (now 90). Splitting the suite into shards, each its own CI job, or
trimming the slowest tests would keep each run well inside its limit without raising it every
cycle.

*Target: 2.9.x · Horizon: near-term, small · Depends on: — · Refs: `.github/workflows/tests.yml`*
**Seed:** [`issues/ci-suite-split.md`](issues/ci-suite-split.md) · *status: unshaped*

## The Python API does not hold explicit arguments to the numeric ranges

`bounded-inputs` holds every option, configuration key and variable to one table of ranges, and the
Python API's configuration-derived defaults with them. An argument a Python caller passes explicitly
is used as given, by the maintainer's ruling (2026-11-24), and the ranges are only documented. Check
each parameter that mirrors a setting through the same parsers and raise `ValueError` before work
starts.

*Target: 2.10.0 · Horizon: mid-term, small · Depends on: — (`bounded-inputs` landed, #125)
· Refs: `spec/bounded-inputs/GOAL.md` (C3)*
**Seed:** [`issues/api-argument-ranges.md`](issues/api-argument-ranges.md) · *status: unshaped*

## Docs and runtime surfacing

Behaviour that is correct or deliberate but unannounced: `--no-confirm` silently disables orphan
recovery, captured output is stranded on client hosts under an undocumented shared-filesystem
assumption, our `{.}` means *dirname* where GNU Parallel's strips the extension (a silent
porting trap worth settling before v3 freezes the token names), the absence of input combinators is
a stance rather than an omission, and cross-host timing aggregates assume synchronised clocks.

*Target: 2.9.x · Horizon: near-term · Depends on: — · Refs: —*
**Seed:** [`issues/docs-and-runtime-surfacing.md`](issues/docs-and-runtime-surfacing.md)

## Eviction and cancellation cannot reach a running client

Two symptoms of one gap: the server has no channel on which to say anything to a client. An evicted
client is never told to stop, so a merely-partitioned node keeps executing while its tasks run
elsewhere; and `hs update --cancel` marks rows terminal without touching the process. Both need
a server→client control path — and `zone-dispatch`'s request-return surface (#78) is meant to be
that seam, so this waited rather than building one twice.

*Target: 2.10.0 · Horizon: mid-term · Depends on: `zone-dispatch`'s request path (landed, #78) ·
Refs: the corruption half was closed separately by `writeback-scoped-conditional` (#70);
`hypershell/hypershell-nextflow` Part III*
**Seed:** [`issues/evicted-client-fencing-and-cancel-reach.md`](issues/evicted-client-fencing-and-cancel-reach.md)

## A task whose confirmation has not landed is invisible to orphan recovery

Orphan recovery finds an evicted client's rows by `client_id`, which only the client's confirmation
sets, and confirmations are not ordered against eviction. A client evicted before its confirmation
is applied leaves its rows in flight with a NULL `client_id`, never reverted or redispatched; a late
confirmation then names the already-evicted client. Either way the row waits until restart.

*Target: 2.10.0 · Horizon: mid-term · Depends on: — · Refs: `writeback-scoped-conditional` (#70, same
token); relay*
**Seed:** [`issues/stale-confirm-hides-orphan.md`](issues/stale-confirm-hides-orphan.md)

## On the 2.8 line, the queue key can still be given on a command line without a warning

Since #104, 2.9 refuses `-k`/`--auth` on `hs client`, `hs server` and `hs submit -q`, and its docs
no longer show it. The 2.8 line (2.8.7) still takes the option silently, so a long-lived server or
client started by hand shows its key to every user on the host, and the 2.8 help, man pages,
completions and docs still offer it. This is the 2.8.x backport: keep the option there for
compatibility, but warn each time, without the key, naming `HYPERSHELL_SERVER_AUTH` and
`server.auth`, and mark it deprecated in the 2.8 docs. Whether and when to ship it is the
maintainer's call. Pre-existing on the 2.8 line.

*Target: 2.8.x · Horizon: maintainer's call (a 2.8.x hotfix against `master`) · Depends on: — ·
Refs: `key-option-refused` (landed, #104: the 2.9 half); the key hand-off hardening (#80, #81)*
**Seed:** [`issues/key-option-on-command-line.md`](issues/key-option-on-command-line.md) · *status: unshaped*

## `rotatedb` lost-update window

The clone-then-delete rotation concedes its own race in a source comment, and a crash between the
`VACUUM INTO` and the delete leaves rows in both files or neither. Documenting it as offline-only is
cheap now; the mechanism is reworked by the turso rotation work anyway.

*Target: 2.9.x · Horizon: mid-term, low priority · Depends on: — · Refs: turso R8–R11*
**Seed:** [`issues/rotatedb-lost-update-window.md`](issues/rotatedb-lost-update-window.md)

## A queue proxy keeps the stock decref finalizer until its constructor returns

In a process that serves queues in-process, a queue client's proxy gets the decref hand-off only
after the stock proxy constructor returns. If a connection inside that constructor fails while the
server is alive, the half-made proxy keeps the stock finalizer, and a collection on the server's
accept loop can then stall it. Seen only with an injected failure; the window predates the hand-off.

*Target: 2.9.x · Horizon: mid-term, low priority · Depends on: the in-process queue server
(`zone-queue-primitive`, landed, #76) · Refs: `spec/zone-queue-primitive/` (review cycle 4, P4)*
**Seed:** [`issues/queue-proxy-finalizer-swap-window.md`](issues/queue-proxy-finalizer-swap-window.md)

## Handed-off decrefs can outlive their server and reach a same-port successor

A handed-off decref waits for the one sender thread, which under churn falls behind, so it can
reach a successor server on the same port instead of its own and release a live client's queue.
Seen statistically under same-port restart stress in one process; no CLI path restarts that way.

*Target: 2.9.x · Horizon: mid-term, low priority · Depends on: the in-process queue server
(`zone-queue-primitive`, landed, #76) · Refs: `spec/zone-queue-primitive/` (review cycle 4, P5); the
same-port restart entry below*
**Seed:** [`issues/queue-decref-handoff-delay.md`](issues/queue-decref-handoff-delay.md)

## A same-key, same-port restart in one process receives the old server's decrefs

A dropped client of a stopped in-process server, collected after a same-key successor starts on
the same port, sends its decrefs to the successor, which can release a queue a live client holds.
A client that dials the restarted server by another name than its bind host can also reuse a
connection cached for the old server. It came with the in-process server's same-port restart; no
CLI path uses the same key and port.

*Target: 2.9.x · Horizon: mid-term, low priority · Depends on: the in-process queue server
(`zone-queue-primitive`, landed, #76) · Refs: `spec/zone-queue-primitive/` (review cycle 4,
Observations); the hand-off delay entry above*
**Seed:** [`issues/queue-stale-decref-same-port-restart.md`](issues/queue-stale-decref-same-port-restart.md)

## A forked child of a serving process keeps the queue server's port

A child forked from a process that serves queues in-process inherits the listening socket, so after
the server shuts down the port cannot be bound again and new clients hang until the child exits. No
CLI path forks a serving process; only library use sees it.

*Target: 2.9.x · Horizon: mid-term, low priority · Depends on: the in-process queue server
(`zone-queue-primitive`, landed, #76) · Refs: `spec/zone-queue-primitive/` (review cycle 5,
Observations)*
**Seed:** [`issues/queue-forked-child-keeps-listener.md`](issues/queue-forked-child-keeps-listener.md)

## Server-owned queue proxies without reference counting

The in-process queue server closes its "finalizer dials the server" stalls with thread rules that
rest on CPython timing and private internals. The shared queues live as long as the server, so a
client's proxies for them may not need reference counting at all. Proxies built as server-owned
never send a decref, which would make the stall impossible by construction and could let the
hand-off machinery retire. It needs a check of server-side refcount bookkeeping across reconnects
first.

*Target: 2.9.x · Horizon: mid-term · Depends on: the in-process queue server
(`zone-queue-primitive`, landed, #76) · Refs: `spec/zone-queue-primitive/` (review cycles 3–6: C5,
C7–C10)*
**Seed:** [`issues/queue-proxies-without-refcount.md`](issues/queue-proxies-without-refcount.md)

## `hs submit -q` cannot feed a server with a database

`hs submit -q` puts bundles on a server's live queue, which only a server without a database
serves. Against a server with a database, 2.8.x and 2.9.0a2 ran the tasks, but the server's Confirm
and Receiver threads each died on an uncaught `StaleDataError`, after which it recorded no results
for the rest of the run; at the unreleased `ec75169` only the Confirm thread died and those tasks'
results were refused as stale. In zone-dispatch, before its review-1 remediation, the submission
hung; it is now refused at once with a clear error. A host that can reach the server but not its
database cannot add work to it.

*Target: 2.10.0 · Horizon: near-term, low priority · Depends on: zone-dispatch (Z2, landed, #78) ·
Refs: `spec/zone-dispatch/REVIEW.md` (cycle 1, F4; cycle 2, F6)*
**Seed:** [`issues/queue-submit-database-server.md`](issues/queue-submit-database-server.md)

## The server cannot listen on IPv6

Both transports listen on IPv4 only, so a server is unreachable on an IPv6-only host or network and
an IPv6 bind address fails. Not a fidelity defect, but recorded here because the TLS address-family
fix aligns the client with the IPv4-only listener rather than widening it; dual-stack serving would
have to move both ends together.

*Target: 2.10.0 · Horizon: long-term · Depends on: — · Refs: `spec/tls-client-address-family/`*
**Seed:** [`issues/ipv6-server-listener.md`](issues/ipv6-server-listener.md)

## Merged output is interleave-corruptible

Concurrent executors write to one shared file description with no line discipline, so long lines
interleave mid-line; there is no grouped, line-buffered, keep-order, or tagged mode. Real, but ranked
last of the fidelity findings on purpose: unlike GNU Parallel, merged stdout is not this tool's
product — the database and the per-task capture files are, and both are byte-faithful today.
Document the current contract now; shape the emitter later.

*Target: 2.10.0 · Horizon: long-term · Depends on: — · Refs: —*
**Seed:** [`issues/output-interleaving-line-atomic.md`](issues/output-interleaving-line-atomic.md)

## Failure-budget halt policy

Group-gating is the only early stop. There is no "abort after N failures", no percentage budget, and
no drain-versus-stop-now distinction, so a campaign whose first thousand tasks all fail for one
environmental reason keeps burning allocation until a human notices. Of the unscheduled items this
is the one most likely to be asked for first.

*Target: 2.10.0 · Horizon: long-term · Depends on: the stop-now variant needs the control path;
drain-only does not · Refs: —*
**Seed:** [`issues/failure-budget-halt-policy.md`](issues/failure-budget-halt-policy.md)

## A submitter that owns its retries cannot opt its tasks out of the server's

Retries are one setting per server. A submitter that retries for itself (Nextflow, an agent) gets
its failed tasks run twice: once by HyperShell, in the old work directory, and once by itself. It
can attach only to a site run with `--max-retries 0`, which takes retries away from every other task
there. A per-task mark (a column or a reserved tag) would let it opt out alone.

*Target: 2.10.0 · Horizon: mid-term, small · Depends on: — · Refs: `hypershell/hypershell-nextflow`
(`DESIGN.md` item 9; its Part III)*
**Seed:** [`issues/per-task-retry-opt-out.md`](issues/per-task-retry-opt-out.md) · *status: unshaped*

## Live progress and ETA

Watching a campaign means polling `hs list --count` against the database the scheduler is contending
on. The numbers are already computed server-side for the autoscaler's pressure signal; a periodic log
line costs almost nothing, and an `hs top`-style view is the larger version.

*Target: 2.10.0 · Horizon: long-term · Depends on: — · Refs: —*
**Seed:** [`issues/progress-eta-surface.md`](issues/progress-eta-surface.md)

## Head-of-line blocking on unstartable tasks

An executor that cannot acquire resources for its current task retries that same task rather than
yielding the slot, eroding throughput when declarations are mis-sized — and looking busy while it
does. Zones reduce how often this happens without fixing the mechanism.

*Target: 2.9.x · Horizon: long-term · Depends on: — · Refs: —*
**Seed:** [`issues/head-of-line-blocking.md`](issues/head-of-line-blocking.md)

## A client takes work it cannot start while other clients have room

A client asks for work whenever an executor thread is free, and its request says nothing about free
cores, so it can hold a wide task it cannot start while another client could. On Gautschi the first
client to connect took all six 32-core tasks of a run; the sixth waited 20 s on that node while two
other nodes had cores free. The wait inside one client is the head-of-line entry above. Moving work
between clients needs capacity in the request, or a hand-back.

*Target: 2.10.0 · Horizon: mid-term · Depends on: — · Refs: `issues/head-of-line-blocking.md`;
`hypershell/hypershell-nextflow` (`DESIGN.md` item 10; its Part III)*
**Seed:** [`issues/client-takes-unstartable-work.md`](issues/client-takes-unstartable-work.md) · *status: unshaped*

## Server CPU per task bounds throughput at small bundle sizes

At bundle size 1, the server's main process runs its own scheduling, confirm and writeback
statements for every task, and the evidence points at its CPU as the throughput ceiling.
`writeback-prebuilt-update` recovers the writeback's share by building that statement once. The
scheduler and confirm paths may carry the same per-call cost, and batching results across bundles
is a further option. Where a commit is slow (SQLite on Lustre), the commits set the ceiling instead:
`nf-hypershell` measured 38 tasks/s there against 77/s with the database on home.

*Target: 2.9.x · Horizon: mid-term · Depends on: `writeback-prebuilt-update` (landed, #73; the
measurement method) · Refs: `hypershell/hypershell-nextflow` reruns its bench when this ships*
**Seed:** [`issues/server-per-task-statement-overhead.md`](issues/server-per-task-statement-overhead.md) · *status: unshaped*

## On PostgreSQL, the reached-group read walks a whole index once every task has finished

Since #118, `hs submit` with a database, `hs cluster FILE` and `hs server FILE` read the reached
group once. On PostgreSQL a table whose tasks have all finished makes that read walk the whole
index before it returns nothing: 0.23–0.79 s at 1M rows against about 0.15 s for the earlier form, and
about 2 s at 3M, with identical results. Reading the pass start first would make it one lookup.

*Target: 2.9.x · Horizon: near-term, small · Depends on: — · Refs:
`spec/submit-input-checks/REVIEW.md` (cycle 2, *Triaged, not findings*)*
**Seed:** [`issues/reached-group-postgres-finished-scan.md`](issues/reached-group-postgres-finished-scan.md) · *status: unshaped*

---

# Part II — The Turso feature cycle, and test infrastructure

A shaped GOAL, already negotiated with dated clarifications, an agreed appetite, non-goals, and
drafted R-IDs. It carries `status: shaped`: the shaping conversation happened, but acceptance into a
cycle has not. Promotion should re-confirm scope against current `develop` and cite anything that has
drifted, then adopt largely as written. It was planned as 2.9.0's feature cycle; on 2026-11-21 the
maintainer moved Turso to 2.10.0, so 2.9.0 ships without it. The entries after it are `unshaped`
test-infrastructure seeds, split out of shipped cycles or found out of cycle, planned for 2.9.x
patches unless their Target says otherwise.

## Turso provider, partition-attached listing, and S3 captured output

Rotation partitions are write-only archives today — `hs list` cannot see them, and SQLite's `ATTACH`
cap forecloses ever querying a long campaign's history as one thing. Turso holds SQLite's contracts
from our side of the code and removes that cap; the official dialect already ships, so the work is
adoption, validation, and the two capabilities it unlocks. Its S3 captured output (R13–R15, built
on the branch as P5) moves to `task-output-storage`, which extracts it into `core.io` (maintainer,
2026-11-26); the GOAL drops those requirements when the cycle is next picked up.

*Target: 2.10.0 · Horizon: mid-term · Depends on: the sequencing after zone, cleared (zone shipped
as `zone-autoscale`, #99; relay, the other half, in #82); R4's per-provider seam in `data/core.py`
shares ground with the resilience feature's pragma defaults · Refs: R13–R15 soften relay's
cross-site output non-goal*
**Seed:** [`issues/turso.md`](issues/turso.md) · *status: shaped*

## The whole test suite on a server database

The suite runs on SQLite only. CI's PostgreSQL job runs three modules across five entries: the
upgrade tests, the writeback's result-to-dispatch match at the data layer
(`tests/test_writeback_postgres.py`) and the TimescaleDB scenarios (`tests/test_timescale.py`). The
rest of the suite never runs on a server, so the scheduler, the writeback end to end, retries and
most of the CLI are never exercised on PostgreSQL or TimescaleDB. A harness selected by
an environment variable would run the whole suite against a server, isolated per test, with the
SQLite-only tests marked and skipped. Split out of TimescaleDB's R9, which ships a dedicated
TimescaleDB scenario module instead.

*Target: 2.9.x · Horizon: mid-term · Depends on: — · Refs: split from `timescale` R9 (ruling
2026-11-02)*
**Seed:** [`issues/server-db-test-suite.md`](issues/server-db-test-suite.md) · *status: unshaped*

## A hung integration test costs the whole CI job timeout

Integration tests run each command as a subprocess with no timeout and no per-test time limit, so
a hang runs the CI job to its `timeout-minutes` and the log names no failing test.
`group-advance-strands-lower-group` hit this with a hang in about 1–3% of grouped runs under load.
A subprocess or per-test timeout would turn a hang into a fast, named failure.

*Target: 2.9.x · Horizon: near-term · Depends on: — · Refs:
`spec/group-advance-strands-lower-group/`*
**Seed:** [`issues/integration-test-hang-timeout.md`](issues/integration-test-hang-timeout.md) · *status: unshaped*

## Test teardown by SIGKILL leaks a 2.8 server's named semaphores on macOS

Tests and the queue bench end each `hs` session with `os.killpg(..., SIGKILL)`, which also kills
multiprocessing's resource tracker before it can unlink the process's POSIX named semaphores. A 2.8
server holds several, so on macOS each kill leaks them until reboot, and the pool runs out:
`multiprocessing.Lock()` then fails with ENOSPC and no 2.8 server starts. A 2.9 server makes none,
so on `develop` the leak is live only in the bench's `skew` runs against a 2.8 build. Teardown should
send SIGTERM first and SIGKILL only what is left.

*Target: 2.9.x, 2.8.x · Horizon: near-term, small · Depends on: — · Refs:
`tests/test_cluster_launch.py`, `tests/bench/bench_queue.py`; the 2.8 line (backport)*
**Seed:** [`issues/test-teardown-sigkill-leaks-semaphores.md`](issues/test-teardown-sigkill-leaks-semaphores.md) · *status: unshaped*

## Relay tests can pass a broken relay, and lose a port race to themselves

The R21 judge passes on records that cannot show what four of its checks name; two reconnect
behaviours survive mutation; and the relay workload tests draw a free port, release it, and hand it
to a relay that binds it later, so a parallel copy can take it first. Smaller: the group check's
cancel and `retried` filters are unpinned, and one start-up test resolves a path under the
developer's own database location. Split out of `relay`'s review.

*Target: 2.9.x · Horizon: near-term, small · Depends on: — · Refs: `spec/relay/` C4-3, C4-4;
`relay-hardening` (landed, #103: the relay abort races and rough edges, each with its own tests)*
**Seed:** [`issues/relay-test-strength.md`](issues/relay-test-strength.md) · *status: unshaped*

## The open-file-limit test fails intermittently and passes on a re-run

`test_queue_limits.py`'s open-file-limit test can wait forever for two distinct clients when one
client takes every quick task. It has cost re-runs on recent pull requests; the fix is small and
test-side. The relay site-key test that shared this entry was fixed by `relay-shutdown-tail` (#115).

*Target: 2.9.x · Horizon: near-term, small · Depends on: — · Refs: CI on #104 and #110*
**Seed:** [`issues/queue-limits-open-file-test-flaky.md`](issues/queue-limits-open-file-test-flaky.md) · *status: unshaped*

## `pytest -n auto` fails at collection

`AGENTS.md` recommends a parallel local run, but some parametrized test ids differ between workers,
so pytest-xdist refuses to start and every run is serial (about 25 minutes). Stable ids, or an
honest `AGENTS.md`, would fix it.

*Target: 2.9.x · Horizon: near-term, small · Depends on: — · Refs: `AGENTS.md` § Commands*
**Seed:** [`issues/pytest-xdist-collection-ids.md`](issues/pytest-xdist-collection-ids.md) · *status: unshaped*

## Tests fail, rather than skip, from the sdist or without an optional extra

Run from the PyPI sdist, as a packager does, tests that read files the sdist leaves out (`AGENTS.md`,
`.agents/`, `spec/` judges) fail, as do two tests that need `croniter` and one that assumes UUIDv7
ordering without its extra. Each should skip with a reason, so a failure always means a defect;
CI keeps running them in full.

*Target: 2.10.0 · Horizon: near-term, small · Depends on: — · Refs: the Homebrew tap assessment
(2026-11-30); `pyproject.toml` sdist include*
**Seed:** [`issues/tests-without-repo-files-or-extras.md`](issues/tests-without-repo-files-or-extras.md) · *status: unshaped*

# Part III — Turso follow-ons

What the Turso provider's vacuum work left open. Turso's multi-process mode is experimental, and the
vacuum went through six review cycles. Each cycle exposed a deeper limit in the engine, and the
`turso` cycle ships `hs initdb --vacuum` under Turso with one known risk flagged in the docs. Both
entries move with Turso to 2.10.0. The first entry gathers the evidence and the second acts on it.

## Reproduce Turso's crash after a killed vacuum without HyperShell

With multi-process Turso, when a vacuum is killed while it folds its compacted image into the
database, the processes that open the database right after it can panic or read an unreadable row.
This happens well below the shared WAL index's capacity. So far it has only been reproduced through
HyperShell's own kill tests, and HyperShell resets Turso's shared-memory file around the vacuum. A
script that uses only `pyturso`, run on macOS and Linux and checked by someone independent, settles
what the claim is. That makes it the headline of the issue we file with the Turso team. The issue
lists the other Turso findings in a table, with an offer to file each one separately.

*Target: 2.10.0 · Horizon: now · Depends on: — (the upstream draft it rewrites lands with `turso`) ·
Refs: feeds the entry below*
**Seed:** [`issues/turso-upstream-repro.md`](issues/turso-upstream-repro.md) · *status: shaped*

## A killed Turso vacuum must not crash the processes that open the database after it

Today an administrator using multi-process Turso has to pause scheduling for a vacuum, and run it
again if it was interrupted. The fix makes a vacuum that is killed at any point leave every process
that opens the database afterwards correct, with scheduling live. Depending on what the
reproduction shows, the route is a Turso release that fixes it, HyperShell serialising the first
opens after an interrupted vacuum, or Turso supporting in-place `VACUUM` in its multi-process mode.

*Target: 2.10.0 · Horizon: when there is evidence or an upstream fix · Depends on:
turso-upstream-repro, or a Turso release · Refs: `spec/turso/` P3, review cycles 4–6*
**Seed:** [`issues/turso-vacuum-concurrent-recovery.md`](issues/turso-vacuum-concurrent-recovery.md) · *status: unshaped*

---

# Part IV — Clients that do not have to trust their server

Three entries, ruled on by the maintainer 2026-11-22. Today a client runs whatever command it is
handed, so whoever controls the server or its database runs code, as the user, on every connected
client. `docs/security.rst` says so: it is the design's trust model, not a hidden defect, so this
work is planned here, not in the security lane. The first entry is the prerequisite, planned for
2.9.0a10: a queue envelope that carries data, not pickled objects, so that a client can distrust its
server at all. Then a 2.10.0 pair, which can ship in either order: signing stops a server from
authoring work, and sandboxing bounds what a signed task can still do.

## A sandbox template around each task confines nothing

A user can wrap each task in a sandbox through `-t/--template`, but `{}` is spliced unquoted into a
`shell=True` line, so the task's own shell syntax runs outside the wrapper:
`bwrap … {}` with `true; curl … | sh` sandboxes `true` and runs the pipeline unconfined. With the
templating contract's quoted token, a wrapper receives the whole task as one argument. The cycle
documents client-side sandboxing as a supported pattern: worked templates for `srt`, `bwrap`,
Landlock and Apptainer, a baseline credential-denying policy, and the whole-client alternative. A
`--sandbox` flag with a fail-closed startup probe is the stretch.

*Target: 2.10.0 · Horizon: near-term, in the 2.10.0 alphas · Depends on: the templating contract's
quoted token (R1 of `issues/templating-and-remote-env-contract.md`; this cycle pulls it in if it
has not shipped); the queue envelope (`spec/queue-wire-codec/`, #123, landed), for the client process itself · Refs: pairs with task
signing below*
**Seed:** [`issues/untrusted-server-client-sandbox.md`](issues/untrusted-server-client-sandbox.md) · *status: unshaped*

## Clients cannot tell a submitter's command from one the server made up

Neither credential HyperShell has speaks to where a task came from: the authkey is shared with the
server, and TLS authenticates the server, which is the party in question. The submitter would sign
each task with an Ed25519 key the server never holds. The server and database carry the signature
untouched, and a client under `--require-signed` runs only what verifies against its own local trust
file, before its expiry and for its audience. `hs update --sign` signs again, but only a command
given with it or a row whose current signature still verifies, never `args` read back from the
database. Open for shaping: the terminal state of a refused task, which today's failure and retry
queries must not pick up, and how much replay of a signed command under retry to allow.

*Target: 2.10.0 · Horizon: near-term, in the 2.10.0 alphas · Depends on: the queue envelope (`spec/queue-wire-codec/`, #123, landed),
to hold against a compromised server · Refs: pairs with
client-side sandboxing above; `spec/update-client-retry/GOAL.md` (#119: never-ran
sentinels are not retried)*
**Seed:** [`issues/untrusted-server-task-signing.md`](issues/untrusted-server-task-signing.md) · *status: unshaped*

---

# Part V — Beyond 2.9.0

Candidates beyond 2.9.0. Each may be taken up, reshaped or declined; an entry here records the idea
and its open problems, and promises nothing. Its Target says whether a release is planned for it:
the submitter lease, the three output-storage cycles and `hs run`'s `srun` semantics are planned for
2.10.0, and relays brought up by `hs cluster` are unscheduled.

## `hs cluster` could bring up its own relays

A single server serves each client connection on its own thread and tops out near 1,000 connected
clients. Relays already lift that ceiling: one server with 100 relays of 100 clients each reaches
10,000. Inside one allocation, though, every relay is brought up by hand. A relay count on
`hs cluster` (and so on `hsx`) would start the whole tree and take it down. The open problems are
splitting the allocation's nodes among the relays, handing each relay its keys the way clients get
theirs, where each relay's database lives, and recovering the work of a relay that dies.

*Target: unscheduled · Horizon: after 2.9.0, maybe · Depends on: relay autoscaling (#100) · Refs:
`hs relay` (#82), key hand-off (#80)*
**Seed:** [`issues/cluster-relay-fanout.md`](issues/cluster-relay-fanout.md) · *status: unshaped*

## A shared site cannot tell a live submitter's tasks from a dead one's

Programs that submit tasks and stay to act on them (the Nextflow executor, hypershell-mcp, agents)
own those tasks, and when one dies its unfinished tasks run on: results nobody will read,
allocations held, and the same work run twice if the owner comes back. A tag can name the owner but
not say whether it is alive, so nothing can clean up unattended on a database many users share. A
*lease* would: a row the submitter claims (kind, key, time to live) and keeps renewing, referenced by
its tasks. A lapsed lease is swept (its unfinished tasks cancelled, never a completed one) and
recorded. A returning owner re-claims its key, with fencing so two live claimants never both own it.
Tasks without a lease behave as today. The open problems are whose clock judges expiry (SQLite
stores naive local times), who sweeps, and reaching tasks already running or held by a relay.

*Target: 2.10.0 · Horizon: in the 2.10.0 series, alongside task signing (maintainer, 2026-11-26);
open whether a lease's owner is the submitter's signing identity · Depends on: a conditional
`Task.cancel_all` (`cancel-all-conditional`, landed, #132); cancel reach for running tasks
(`issues/evicted-client-fencing-and-cancel-reach.md`) · Refs: `hypershell/hypershell-nextflow`
attached mode and its Part III; `issues/untrusted-server-task-signing.md`*
**Seed:** [`issues/submitter-lease.md`](issues/submitter-lease.md) · *status: unshaped*

## Millions of small outputs should land in a few large archives

A `tar://` destination appends each finished task's output to a rolling archive, by a size, count or
time policy as log rotation does. The locator records the member's offset and length, so a reader
range-reads one member and never asks whether the archive changed. Optional per-member zstd or gzip.
Second of three output cycles.

*Target: 2.10.0 · Horizon: 2.10.0 alphas · Depends on: `task-output-storage` (landed, #131) · Refs:
`core/logging.py` rotation and `claim_file_slot`*
**Seed:** [`issues/task-output-bundles.md`](issues/task-output-bundles.md) · *status: shaped*

## Small tasks' output could live in the database

A `stored://` destination sends output to the server in acknowledged chunks over a request of its
own, never inside the result bundles, and the server writes an output table (TOAST on PostgreSQL,
compressed on TimescaleDB). The cap defaults to about 1 MB per stream; the client always keeps its
spool too, so a stream the cap cuts stays recoverable there, and the row says where. Third of three
output cycles.

*Target: 2.10.0 · Horizon: 2.10.0 alphas · Depends on: `task-output-storage` (landed, #131) · Refs: a 2.10.0 wire
addition (a new queue request); later live output for `hs run`*
**Seed:** [`issues/task-output-stored.md`](issues/task-output-stored.md) · *status: shaped*

## `hs run` should behave like `srun`

`hs run -- false` exits 0, an interrupt leaves the task running, a retry is not followed, the
command's quoting is lost, and output comes back only by SFTP from a client that used `--capture`,
so `hs run` under `make -j` does not work. It should exit with the task's status (reserved codes for
HyperShell's own failures, as GNU `timeout` has), cancel its task on a signal, give up at a
`--timeout`, take `hs submit`'s options, and read output from the row's locator through `core.io`.

*Target: 2.10.0 · Horizon: 2.10.0 alphas, after `task-output-storage` · Depends on:
`task-output-storage` (landed, #131) · Refs: `run-exit-status-failure-aware` (declined for `hs cluster`/`hs server`;
`hs run` carries the task's status, maintainer 2026-11-26); `client-io-hygiene`;
`templating-and-remote-env-contract`; `evicted-client-fencing-and-cancel-reach`*
**Seed:** [`issues/run-srun-semantics.md`](issues/run-srun-semantics.md) · *status: shaped*

## A client of another minor release runs silently

A server or relay serves any client that speaks the current work-request protocol, whatever its
release, so a 2.9 client in a 2.10 run ignores settings it does not know (a `task.output` destination
among them) and nothing says so. The client should state its release at connect: another major or
minor release is refused with an error naming both, and another patch release connects with a
warning. A relay applies the rule on both sides.

*Target: 2.10.0 · Horizon: after `task-output-storage` and the 2.9.1 fixes (maintainer, 2026-11-29) ·
Depends on: — · Refs: `PROTOCOL` and `ClientTooOld` in `core/queue.py`; the CLI ruling of
2026-11-29 in `AGENTS.md`; `cluster-launch-failures`; `hypershell/hypershell-nextflow` (a refusal
must read as a failed launch with a reason)*
**Seed:** [`issues/client-server-version-alignment.md`](issues/client-server-version-alignment.md) · *status: unshaped*

## `hs relay` withholds options its roles share

A relay is a server to its site clients and a client of its upstream, but most settings either role
takes on `hs server` or `hs client` can be given to `hs relay` only by configuration. It should take
each option with a meaning for it under the same name, with new names only where a name would mean
the other role. Configuration stays the recommended way to describe a deployment.

*Target: 2.10.0 · Horizon: 2.10.0 alphas · Depends on: — · Refs: `task-output-storage` (`--capture`,
`-o` on `hs relay`); the CLI ruling of 2026-11-29 in `AGENTS.md`*
**Seed:** [`issues/relay-cli-parity.md`](issues/relay-cli-parity.md) · *status: unshaped*

## A zone whose launcher always fails goes unnoticed while another zone has clients

`autoscale.failed_launches` counts one run of failures across the whole cluster, and only while no
client is registered anywhere, so a zone whose launcher always fails keeps being launched into while
another zone works. Failures should be counted per zone, a failing zone stopped on its own, and the
launcher's reason (exit status, last stderr line) recorded where a caller can read it.

*Target: 2.10.0 (maintainer, 2026-11-29) · Horizon: 2.10.0 alphas, small · Depends on: — · Refs:
`hypershell/hypershell-nextflow` (`DESIGN.md` item 8); `cluster-launch-failures`*
**Seed:** [`issues/zone-failed-launches.md`](issues/zone-failed-launches.md) · *status: unshaped*

## Nothing can react to what happens in a run except by polling

A task's start reaches the database only with its result, an inserted task waits for `server.poll`,
and there is no supported place to attach behaviour. Rather than a bespoke path for each, one event
system: named events for tasks, clients, zones and relays, with plugins as named packages under a
namespace-only `hypershell.plugin` that subscribe to them. Needs a design conversation with the
maintainer before shaping.

*Target: unscheduled · Horizon: design first (maintainer, 2026-11-29) · Depends on: — · Refs:
`hypershell/hypershell-nextflow` (`DESIGN.md` items 2 and 3: a start event, wake on submit)*
**Seed:** [`issues/event-system.md`](issues/event-system.md) · *status: unshaped*

## GPUs and other accelerators are not resources

Cores and memory are declared per task and admitted per client; accelerators are not, so a task
infers its device from its executor slot. GPUs, XPUs and TPUs should be counted, in fractional slots,
admitted and bound per task the way cores and memory are.

*Target: unscheduled · Horizon: — · Depends on: — · Refs: `hypershell/hypershell-nextflow`
(`DESIGN.md` item 5); `stance-declared-resource-accounting`*
**Seed:** [`issues/accelerator-resources.md`](issues/accelerator-resources.md) · *status: unshaped*

## Programs that drive HyperShell reach into its internals

The plugin's bridge and `hypershell-mcp` each submit, read status and cancel through
`hypershell.data` directly, with no compatibility promise. A documented, versioned interface for
those three operations (a Python API, a JSON-lines command, or both) would give them one.

*Target: unscheduled · Horizon: — · Depends on: `cancel-all-conditional` (landed, #132) · Refs:
`hypershell/hypershell-nextflow` (`DESIGN.md` item 4); `hypershell-mcp`; `event-system`*
**Seed:** [`issues/programmatic-interface.md`](issues/programmatic-interface.md) · *status: unshaped*

## Retire the forked queue manager

`SecureManager.start` still serves the queue from a forked child, though every command serves
in-process through `QueueServer`. Only one test uses it, but it keeps a second server path in the
decref and handshake logic. `SecureManager` is public, so retiring the method is a 2.10.0 interface
change. Deferred by `queue-wire-codec`, which gives the path the new codec unchanged. Also in scope:
`SecureManager` used directly as a client should build its proxies only from the methods its caller
registers, as HyperShell's own client has since #123.

*Target: 2.10.0 · Horizon: after 2.9.0, small · Depends on: — (`queue-wire-codec` landed, #123) · Refs:
`src/hypershell/core/queue.py` (`SecureManager.start`, `_child_bootstrap`)*
**Seed:** [`issues/retire-forked-manager.md`](issues/retire-forked-manager.md) · *status: unshaped*

---

## A release builds and publishes its Homebrew formula and bottles in GitHub Actions

The tap is updated by hand on one Mac, and its bottles serve macOS 27 on Apple silicon only. A
workflow triggered by a release would bump that series' formula and build bottles for more than one
macOS release, Intel if cheap, and Linux, with the maintainer's approval kept as a gate. A goal, not
yet a build (maintainer, 2026-12-01).

*Target: unscheduled · Horizon: after the 2.10 cycles · Depends on: — · Refs:
`hypershell/homebrew-tap` README; `hs-release` Step 10a; `.github/workflows/publish.yml`*
**Seed:** [`issues/homebrew-release-actions.md`](issues/homebrew-release-actions.md) · *status: unshaped*

# Settled questions

Recorded so they are not re-raised by the next review. These carry `status: declined` or
`status: accepted-behaviour` and are **not** queue entries — read one before re-filing the thing it
describes. Work that *shipped* leaves no entry here: the code refutes a re-filing on its own, and
`spec/{slug}/` holds the account.

- **`CANCEL_STATUS = -1` overlapping death-by-SIGHUP is intended.** Reported as high-severity silent
  task loss; judged a subtly useful property instead — `kill -1` on a task node reads as *cancel this
  task*, and the semantics that follow are the wanted ones. The residue is documentation, not
  behaviour. → [`issues/stance-cancel-status-signal-collision.md`](issues/stance-cancel-status-signal-collision.md)
- **Resource gating stays declared, not measured.** Measured memory/load gates and adaptive straggler
  timeouts fit GNU Parallel's single-machine model; under a batch scheduler the node's allocation is
  already enforced externally, and pressure-driven kill-and-requeue is actively wrong against our
  new-row retry chain. Declined as standing debt, not refused forever — the conditions that would
  change the answer are written down. → [`issues/stance-declared-resource-accounting.md`](issues/stance-declared-resource-accounting.md)
- **A run whose tasks failed still exits 0.** Reported as the process contract discarding failures;
  declined by the maintainer (2026-11-14): "a non-zero exit in HyperShell is an application failure.
  Failed tasks are an expected part of any pipeline and do not constitute a non-zero exit for
  HyperShell itself." → [`issues/run-exit-status-failure-aware.md`](issues/run-exit-status-failure-aware.md)

# A note on security work

Security hardening is tracked separately and is **not** listed here. Fixes land as ordinary public
commits and PRs, and `docs/security.rst` discloses known limitations honestly — but a standing,
ranked inventory of unremediated weaknesses in a released version is not something to publish. See
the deferral table in [`AGENTS.md`](AGENTS.md) for how the two lanes divide.
