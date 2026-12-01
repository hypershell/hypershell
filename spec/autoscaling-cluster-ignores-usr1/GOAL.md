# GOAL — SIGUSR1 drains an autoscaling cluster or server and ends the process

> **Origin spec.** The *what* and *why* — the locked contract `hs-review` grades against.
> The *how* lives in [`PLAN.md`](PLAN.md) and [`TECH.md`](TECH.md) (written by `hs-plan`).
> Keep this at the right altitude: solved and bounded, but not over-specified — leave design
> freedom for the plan. Edit requirements here; do **not** silently drift them during build.

- **slug:** autoscaling-cluster-ignores-usr1
- **kind:** fix
- **appetite:** small  ·  *from the seed. C1 below may widen it: if the foreman picks a relay-side
  change for an idle relay, round up to `big`.*
- **target:** 2.9.1  ·  *seed `target: 2.9.x`; the maintainer set it for 2.9.1, built right after
  2.10.0a1 (2026-11-29) and cherry-picked onto `master`. The fix must apply cleanly to tag `2.9.0`
  as well as to `develop`.*
- **GOAL sign-off:** delegated to the foreman for this series (maintainer's ruling). The questions
  in **Clarifications** are the foreman's to answer before `/hs-build`.

## Problem

SIGUSR1 (and SIGUSR2) is HyperShell's cooperative stop: the scheduler loads no more work, clients
finish what they hold and are told to shut down, and the process exits. A local `hs cluster` does
this in seconds. An autoscaling one does the first two and then stays up. **Pre-existing**: first
seen on 2.9.0a8, still on `develop`.

Reproduced again while shaping, on `develop` `5ce43299` (macOS, SQLite, throwaway site):
`hs cluster --forever --autoscaling dynamic -P 2 -I 1 -X 0 -Y 1 --launcher env -T 300 -H 127.0.0.1`,
two `sleep 1` tasks submitted and completed, then `kill -USR1`. The log shows `Signal interrupt
(SIGUSR1)`, `Disconnect received` on the client, the client's row with `disconnected_at` written,
the server thread's `Done`, and `Autoscale client disconnected`. The cluster process kept logging
autoscale checks and was still running 30 s later; it ended only on SIGTERM (exit 143). The same
run with `-I 0` and no task (no client ever connected) also stays up after SIGUSR1; there the
server thread itself never reaches `Done`.

As read (unverified until `/hs-plan`): `AutoScalingCluster.run_with_exceptions` waits on the
autoscaler before it waits on the server (`cluster/remote.py:1066-1083`), and the autoscaler's
machine loops through WAIT and CHECK (`cluster/remote.py:576-605`) without looking at the signal or
at the server.

`hs server --autoscaling` with relay sites has the same shape: it logged the signal and was still
running about a minute later (2.9.0a9, two relays connected, 2026-11-23); SIGTERM stopped it at
once. As read: `AutoScalingServer.run_with_exceptions` (`cluster/topology.py:622-628`) waits on the
topology publisher, which never ends by itself, before the server. Reading the relay's puller also
shows that a relay holding no site client never asks the server for work, so it would never be
told to shut down (`relay/upstream.py` `UpstreamPuller.gate`).

What it costs a caller: a program that owns an autoscaling cluster and wants it gone cannot ask it
to drain. `nf-hypershell` (the Nextflow executor, `hypershell/hypershell-nextflow`) ends its managed
cluster with SIGTERM for that reason, and any client still connected then is killed: its batch job
is recorded as failed (`FAILED 0:9` on a Slurm test cluster, 2.9.0a8) and its row never gets its
`disconnected_at`. The same applies to an operator, or a batch script's `--signal=USR1@…`, aimed at
an autoscaling cluster or server.

**Downstream requirements** (`hypershell/hypershell-nextflow`, `DESIGN.md` *What HyperShell should
grow*, item 6, posted 2026-11-29): SIGUSR1 to an autoscaling `hs cluster`, and to
`hs server --autoscaling` with relay sites, ends the process with exit 0 after its clients are told
to shut down; clients that drain record their disconnect and their own jobs exit 0; and the drain
takes bounded time, so a caller can send SIGUSR1, wait a grace period, then fall back to SIGTERM.
The plugin's Part II (`drain-on-sigusr1`) waits on a release carrying this.

## Outcome / vision

SIGUSR1 and SIGUSR2 mean the same to an autoscaling cluster or server as to every other cluster or
server: nothing more is loaded, launched or published, the clients and relays connected drain and
disconnect, and the process exits 0 once they have. A caller can predict how long that takes from
what it already handed out.

## Acceptance criteria (the contract)

"The signal" below is SIGUSR1 or SIGUSR2. "Autoscaling cluster" is `hs cluster --autoscaling` in
either policy, with or without zone discovery. "Autoscaling server" is `hs server --autoscaling`
with relay sites.

- **R1** — WHEN an autoscaling cluster receives the signal, it SHALL launch no further client, in
  its own zone or any discovered zone.
- **R2** — WHEN an autoscaling server receives the signal, it SHALL publish no new client targets
  to its relay sites.
- **R3** — WHEN an autoscaling cluster or server has received the signal and every client or relay
  connected to it has disconnected (or been evicted), the process SHALL exit with status 0 within
  10 seconds, without waiting for an idle timeout, a scaling period or a further signal. For the
  cluster this also waits for every client process it launched to exit (see C3).
- **R4** — IF the signal arrives while no client (cluster) or relay (server) is connected, including
  when none has ever connected, THEN the process SHALL exit with status 0 within 10 seconds, once
  any client it launched before the signal has started, been told to shut down and exited.
- **R5** — WHEN the signal arrives, each client connected to an autoscaling cluster SHALL finish the
  tasks it holds and those already staged for it, then disconnect: its row SHALL have
  `disconnected_at` written and SHALL NOT be marked evicted, and its process SHALL exit 0.
- **R6** — WHEN the signal arrives, each relay connected to an autoscaling server SHALL be brought
  to end its upstream registration, its site clients finishing what they hold, including a relay
  that holds no site client at that moment, so that no relay holds the server up. *(Mechanism and
  scope: C1.)*
- **R7** — The drain SHALL be bounded by work handed out before the signal: after it, no task is
  loaded and no client is launched, so the time to exit is at most the longest remaining work of any
  one client: the sum of the remaining runs of the tasks it holds and has staged, which run on its
  task threads (each capped by its walltime, `-W`, when one is set), plus the
  start-up of a client launched before the signal and not yet registered (including its
  `--delay-start`), plus one eviction period (`server.evict`) for a client or relay that stops
  beating, plus two `relay.upstream.heartrate` periods for an idle relay to learn it is retired (C1), plus
  the R3 allowance. The user docs SHALL state this bound.
- **R8** — Tests SHALL send SIGUSR1 to an autoscaling cluster with a client connected and with none
  connected, and to an autoscaling server with a relay connected, and assert the exit status, that
  each process exits within its bound, and (cluster) that the client's row is disconnected, not
  evicted.

## Non-goals (no-gos)

- **No new option or setting** for a drain deadline or hard cap. A caller bounds its wait with its
  own grace and SIGTERM. Any such option would need the maintainer's approval under the CLI ruling
  of 2026-11-29 (see C4).
- **SIGTERM, SIGINT and process-group teardown** are `issues/process-group-signal-teardown.md`.
- **No change to `hs relay`'s own signal handling** (the relay carve-out, `invariants.md` §8), and
  none to plain `hs server` or to non-autoscaling `hs cluster` modes, which already exit.
- **No forwarding of SIGUSR2 to clients** to interrupt their tasks; SIGUSR2 to the server or cluster
  stops it exactly as SIGUSR1 does.
- **No change to the server's scheduler, dispatcher or heart monitor rules for other callers** unless
  C2 rules otherwise.
- Per-zone failed launches (`zone-failed-launches`, 2.10.0) and the docs tier 4 guide (it sends
  SIGTERM to the server and SIGUSR1 only to relays).

## Clarifications

Proposed in shaping on 2026-11-29 by the shaping agent, which could not ask the maintainer. GOAL
sign-off is delegated to the foreman for this series. **C1 to C4 are open: questions the foreman must
answer before `/hs-build`.** `/hs-plan` designs to the proposal in each and keeps the affected work
in its own phase, so a different answer changes that phase, not the rest.

- **C0 — Kind, appetite, target** (seed, `status: unshaped`): `fix`, appetite `small`, target
  2.9.1 (maintainer, 2026-11-29). The seed's R1 to R4 were input, widened by two cases the shaping
  probe and a read of the relay puller found: no client ever connected (R4), and an idle relay (R6).
- **C1 — Ruled (foreman, 2026-11-29): how does an idle relay learn the server is draining?** A relay with no
  site client never asks for work, so it never hears the shutdown reply, keeps beating, and holds
  the autoscaling server up forever. Options: **(a)** once signalled, the server's topology names
  every relay identity that has no site client as retired (the existing `retired` set), so the relay
  ends through its retirement path; no relay change and no protocol change, so it works with 2.9.0
  relays; its log says "retired", which reads oddly. **(b)** a relay change: an idle zone asks once
  per period, so it hears the shutdown; needs a 2.9.1 relay, widens the appetite. **(c)** drop R6's
  idle case: an idle relay holds the server until SIGTERM, which fails the downstream requirement.
  **Ruling: (a).** It works with 2.9.0 relays, which 2.9.1 must serve; the log wording is cosmetic,
  and R7 names two `relay.upstream.heartrate` periods for it (amended 2026-12-01, below).
- **C2 — Ruled (foreman, 2026-11-29): where the no-client exit (R4) lives.** Today the server's heart monitor
  waits for a first client before it can end. **(a)** the autoscaling cluster and server wrappers
  stop their server once the signal has been seen, nothing is connected and no launched client is
  still running; plain `hs server` is unchanged. **(b)** the heart monitor ends on the signal with no
  client ever seen, which also changes plain `hs server` on SIGUSR1 (`server.py`, high blast radius).
  **Ruling: (a).** Plain `hs server` and `server.py` are not touched by a patch release.
- **C3 — Ruled (foreman, 2026-11-29): does the cluster wait for its launched client processes to exit?** A
  client that has disconnected may still be running briefly; if the cluster exits first, a client
  run as a job step inside the cluster's own allocation can be killed with it and recorded as
  failed. *Proposed: yes, as `RemoteCluster` already does after its server ends
  (`cluster/watch.py::watch_launched`); a process still running after a short bounded wait is
  warned about by pid and left, not killed.* **Ruling: yes, as proposed**, a 5-second wait.
- **C4 — Ruled (foreman, 2026-11-29): is R7's bound enough for the downstream caller?** R7 bounds the drain by
  work already handed out, not by a fixed time; without `-W`, one long task holds it. A fixed cap
  would be a new option or setting: under the CLI ruling of 2026-11-29 an option needs the
  maintainer's explicit approval, and none is planned here. **Ruling: R7 as written**; the caller
  chooses its grace period and falls back to SIGTERM. A fixed cap is not part of this fix.

- **Q:** May the fix touch `server.py` after all? — **A:** Yes, minimally (maintainer, 2026-11-29,
  at review cycle 1, F1): the heart monitor gains a hold check, empty by default so plain `hs server`
  is unchanged, which the autoscaling cluster sets while any client it launched before the signal is
  still running and has not registered. That client then registers, is told to shut down, and exits
  0. This narrows C2's ruling, which kept `server.py` out of the patch.
- **Q:** Is R7's bound per task or per client? — **A:** Per client: a client runs what it holds and
  has staged on its task threads, so the bound is the largest sum over one client, as R7 now reads
  (foreman, 2026-11-29, at review cycle 1, F2).
- **Q:** How does the hold tell a client still starting from one that registered and left, when a
  launched process cannot be matched to its registration? — **A:** By discounting failed exits
  (maintainer, 2026-11-30, at review cycle 2, F1): the hold applies only while a launched process is
  still running and the server's registrations are fewer than the launches less those that exited
  non-zero. A launch that never started exits non-zero and stops counting; a client that drained
  exits 0 and still counts. The remaining gap, a registered client exiting non-zero while another is
  still starting, needs two faults at once and is accepted; it ends as 2.9.0 does. Exact matching
  would change the client's command line or the schema and is out of scope for this patch.
- **Q:** After an idle period, the drain waits out the scheduler's back-off (up to `server.poll`)
  before the signal is read. Fix or document? — **A:** Fix, in a fourth build and review cycle beyond
  the usual three (maintainer, 2026-11-30, at review cycle 3, F1): when the autoscaling cluster or the
  autoscaling server sees SIGUSR1 or SIGUSR2, it calls the scheduler's existing `wake()` so the signal
  is read at once. `server.py` is not changed for this. The same delay on non-autoscaling clusters is
  pre-existing and stays out of scope (`issues/sigusr1-drain-open-stdin.md`).
- **Q:** A relay that launched a site client just before the signal reports it only on its next
  heartbeat, so the drain can retire it as idle and the relay then kills that client. Fix or defer?
  — **A:** Fix, in a fifth build and review cycle (maintainer, 2026-11-30, at review cycle 4, F1):
  while the server drains, a relay is retired as idle only on a heartbeat received after the signal
  that still reports no site client. This costs up to two `relay.upstream.heartrate` periods, not one
  as first stated; R7 and C1 are amended to match (next Clarification). The key's name in R7 and C1 is corrected from the shorthand `relay.heartrate`
  (review cycle 4, F2).
- **Q:** Waiting for a post-signal beat makes an idle relay slower to drain than R7's one period:
  the relay first reports no site client on a beat after the signal, up to one period later, and
  reads its retirement only on the beat after that. Amend the bound or narrow the rule? — **A:**
  Amend (maintainer, 2026-12-01, after the fifth build): R7 and C1 name two
  `relay.upstream.heartrate` periods for an idle relay to learn it is retired (about 20 s at the
  default). The rule is not narrowed, and the user docs state two periods.
- **Q:** A relay that has not yet read a version raising its target, published just before the
  signal, reports no site client on its first beat after the signal, then reads that version and
  launches; the drain retires it and the relay SIGTERMs that client while it starts. Fix or accept?
  — **A:** Accept as a known gap (maintainer, 2026-12-01, at review cycle 5, F1): the killed client
  holds no task and R7's bound holds. Closing it, and its sibling on a relay that has site clients,
  needs the relay to learn the server is draining (C1(b)), seeded for 2.10.

## Related materials

- Seed: `issues/autoscaling-cluster-ignores-usr1.md`
- Downstream: `hypershell/hypershell-nextflow` `DESIGN.md`, *What HyperShell should grow*, item 6
  (2026-11-21; requirements posted 2026-11-29); its Part II `drain-on-sigusr1`.
- Related seed: `issues/process-group-signal-teardown.md`.
- Source: `src/hypershell/cluster/remote.py` (`AutoScaler`, `AutoScalingCluster`),
  `src/hypershell/cluster/topology.py` (`TopologyPublisher`, `AutoScalingServer`),
  `src/hypershell/cluster/watch.py`, `src/hypershell/relay/upstream.py` (`UpstreamPuller.gate`),
  `src/hypershell/server.py` (`Scheduler.load_bundle`, `HeartMonitor.switch_mode`),
  `docs/_include/signals.rst`.
