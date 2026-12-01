# PLAN — SIGUSR1 drains an autoscaling cluster or server and ends the process

> **Status:** Draft for review · **Last updated:** 2026-11-29
> **Authoritative technical design.** The *how*. Vision/contract is [`GOAL.md`](GOAL.md);
> the phased executable roadmap is [`TECH.md`](TECH.md). Backing detail is in
> [`research/`](research/). Every design element traces to a GOAL R-ID.

## 1. Summary

The server side of the drain already works; the two autoscaling wrappers do not let it finish.
`AutoScalingCluster` and `AutoScalingServer` each wait on a machine that never ends by itself (the
autoscaler; the topology publisher) before they wait on their server. The fix makes each machine
stop on the signal, makes each wrapper join its server while the machine runs, and closes the two
cases the probes found beyond the seed: a server no client or relay ever reached, and a relay with
no site client, which never hears the shutdown. Every change is in `cluster/remote.py` and
`cluster/topology.py`, files that have not diverged from `2.9.0` where this touches them. No server,
client, relay, model or command-line change.

The work for open questions C1 to C3 sits in its own phases (P2, P4, and the wait in P1), designed
to the GOAL's proposal in each. A different ruling changes that phase only.

## 2. Design

### 2.1 Autoscaler stops on the signal (R1) — `cluster/remote.py`

- `AutoScaler` gains `signalled: bool = False` beside `exhausted`, and a helper that reads
  `check_signal() in (SIGUSR1, SIGUSR2)`; the first time it is true it sets `signalled`, logs
  `Autoscale stop (SIGUSR1: launching no more clients)` at INFO once, and the state returns FINAL.
- The poll goes at the top of `init`, `wait`, `check` and `scale` (every state that can lead to a
  launch), so a signal between a check and its scale launches nothing. `invariants.md` §5: the FSM
  does not poll, so each state that must see the signal polls it. The flag is never reset (§8).
- This covers the zone-discovering autoscaler (`launch_for`) too: both run in the same machine and
  launch only from SCALE.

### 2.2 The cluster joins its server, then its launched clients (R3, R5) — `cluster/remote.py`

`AutoScalingCluster.run_with_exceptions` becomes:

1. `server.start()`, `server.wait_scheduling()`, `autoscaler.start()` (unchanged).
2. Join the autoscaler in steps of `WAKE_INTERVAL` while both it and the server are alive.
3. If the autoscaler ended `exhausted`: the existing failed-launches path, unchanged.
4. If the server has ended (or the autoscaler ended `signalled`): `autoscaler.stop(wait=True)` if
   it still runs. The machine is halted, nothing more is launched.
5. While the server is alive: the no-client rule (2.3) at each step.
6. `server.join()` — re-raises the server's failure, if any.
7. Wait for the launched clients (C3): every process still in the actuator's `clients` is waited on
   in steps up to `LAUNCHED_EXIT_WAIT` (5 s) in all; each exit is recorded as `clean()` already
   does (INFO for 0, WARNING naming pid, zone and status otherwise); a process still running after
   the wait gets one WARNING by pid and is left. Never terminated (§11, "the autoscaler never
   terminates clients"). Implemented as a small helper in `cluster/watch.py` beside
   `watch_launched`'s own final wait, so the two cannot drift.

`stop()` is unchanged.

### 2.3 A signalled cluster with no client stops its server (R4) — `cluster/remote.py` (C2)

At each step of 2.2.5: if the signal has been seen, the autoscaler is halted, no launched client
process is still running (`actuator.clean()` then `actuator.clients` empty), and
`server.heartmonitor.machine.startup_phase` is still true (no heartbeat ever received), then
`server.stop(wait=True)` and continue to 2.2.6. This is the relay's rule for its relay-local
server (`RelayThread.stop_site`). A launched client that has not yet registered keeps the cluster
waiting: it registers, is told to shut down, exits 0, and the server ends by itself (its start-up,
including `--delay-start`, is in R7's bound). Nothing is staged before a first client asks, so
stopping that server loses nothing. If a client connected earlier and left before the signal, the
heart monitor is past its start-up phase and the server ends by itself.

### 2.4 The publisher stops publishing; the server wrapper joins its server (R2, R3, R4) — `cluster/topology.py`

- `TopologyPublisher` polls the signal at the top of `wait` and `check`. Once signalled it never
  plans or publishes new entries again (R2); it logs `Autoscale stop (SIGUSR1: publishing no new
  targets)` once. What it does next is 2.5; until P4 lands it goes to FINAL.
- `AutoScalingServer.run_with_exceptions` mirrors 2.2: join the publisher in `WAKE_INTERVAL`
  steps while both live; once the server has ended, `publisher.stop(wait=True)`; while the server
  lives after the signal, apply 2.3's no-client rule with "no relay ever connected"
  (`startup_phase`), with no launched processes to wait for; then `server.join()`.

### 2.5 Idle relays are retired once the server drains (R6) — `cluster/topology.py` (C1)

Once signalled, the publisher does not halt: it enters a DRAIN state that runs every period (the
same `wait_check`) until the thread is stopped. Each pass:

- takes `registry.snapshot()`;
- groups the records by relay `instance` (a record with no instance key stands alone) and marks an
  instance idle when every one of its identities advertises `clients == 0`;
- republishes the last topology with the same version and entries, `checks` unchanged, and
  `retired` = the topology's own `retired` ∪ every identity of an idle instance.

The relay reads the topology after each beat (`relay.heartrate`, 10 s), sees `"retired": true`,
runs `RelayThread.retire`, and ends with a final heartbeat; the server's heart monitor then has no
beat left and ends. A relay with site clients is not retired: it asks, is told to shut down once
its zone's staged rows are served, and ends as at the end of any run. One that becomes idle later
(its site clients finished, but it is still waiting) is retired at the next pass. No version
change, no new entries (R2 holds), no relay or protocol change; works with 2.9.0 relays.

The relay's exit status after retirement must be 0 (R6 together with R3's "exit 0" for the
server's view; the relay's own status is checked in P4's test, and if it is not 0 that is a
finding for the foreman, not a relay change made here).

### 2.6 The drain bound in the docs (R7) — `docs/_include/signals.rst`

One paragraph under `SIGUSR1`, marked `.. versionchanged:: 2.9.1`: an autoscaling cluster or server
launches and publishes nothing more, its connected clients and relays finish what they hold and
what is already staged for them, and the process exits 0 once they have. The time this takes is
bounded by work handed out before the signal: the longest remaining task already held or staged
(capped by its walltime, `-W`, when one is set), the start-up of a client launched before the signal
and not yet connected (including `--delay-start`), one relay heartbeat period for an idle relay to
read that it is retired (`relay.heartrate`), and one eviction period (`server.evict`) for a client
or relay that stops beating. A caller wanting a hard limit sends SIGUSR1, waits its own grace, and
then SIGTERM. The same include is used by `docs/config.rst` and `docs/manual.rst`, so one edit
covers both.

### Requirement → design map

| R-ID | Design element(s) that satisfy it |
|------|-----------------------------------|
| R1   | 2.1: `AutoScaler` polls the signal in `init`/`wait`/`check`/`scale`, ends FINAL, `signalled` |
| R2   | 2.4: `TopologyPublisher` polls the signal; no plan or new entries after it (2.5 republishes the same entries) |
| R3   | 2.2 and 2.4: wrappers join the server while the machine runs, stop the machine once the server ends; 2.2.7 waits for launched clients |
| R4   | 2.3 (cluster) and 2.4 (server): stop a signalled server whose heart monitor never received a heartbeat once nothing launched is running |
| R5   | Existing server drain (research 01, probe 1), now reached; 2.2.7 keeps the cluster up until its clients' processes exit |
| R6   | 2.5: DRAIN state retires idle relay instances through the topology's `retired` set |
| R7   | 2.6: the bound in `docs/_include/signals.rst`; nothing after the signal loads, launches or publishes (2.1, 2.4) |
| R8   | Tests in P1 to P4 (§6) |

## 3. Invariant gate (AGENTS.md constitution check)

Gate 1 (before research) listed §5, §6, §8, §11, §12; nothing in the GOAL is at odds with them.
Gate 2, against this design:

- **§5 Concurrency** — every new wait is a bounded join step (`WAKE_INTERVAL`), never untimed.
  `AutoScalerThread.stop` and `TopologyPublisherThread.stop` already halt the machine before
  `super().stop()`. The new signal polls are explicit in each state, as §5 requires. The DRAIN state
  has an `actions` entry and returns the next state.
- **§6 Shutdown ordering** — the server's own order is untouched: the wrappers only decide *when*
  to join or stop it. The no-client stop (2.3) uses `ServerThread.stop`, as the failed-launches path
  and the relay already do; with no client ever connected nothing is staged or confirmed.
- **§8 Signals** — read with `check_signal()`, never reset. The relay carve-out is untouched; no
  handler is added; SIGTERM is not captured.
- **§11 Cluster orchestration** — the autoscaler still never terminates a client (2.2.7 waits and
  warns, never kills). No change to `client_launch()` or to launched arguments. The publisher still
  terminates nothing; retirement is the relay's own path, triggered by the existing `retired` set.
  The failed-launches exit (exit 5) is unchanged and still checked first.
- **§10 Command line** — no option, argument or default changes, so the CLI ruling of 2026-11-29
  is not engaged.
- **§12 Conventions** — user-visible: `docs/_include/signals.rst` with `.. versionchanged:: 2.9.1`
  in the same commit as the behaviour it describes: P1 writes the cluster's paragraph, P3 and P4
  extend it for the server and its relays. Tests carry `@mark.unit` / `@mark.integration`.

### Deviation justifications

| Deviation | Why needed | Simpler alternative rejected because |
|-----------|-----------|--------------------------------------|
| The wrappers read `server.heartmonitor.machine.startup_phase` (a server internal) | R4: a server no client ever reached cannot end by itself | Changing `HeartMonitor` (C2 (b)) changes plain `hs server` on SIGUSR1 and edits `server.py`; the relay already reads the same flag for the same reason |
| The publisher keeps running after the signal (DRAIN) instead of halting | R6: an idle relay never asks, so only the topology can reach it | A relay change (C1 (b)) needs 2.9.1 relays and widens the appetite; dropping the case (C1 (c)) fails the downstream requirement |

## 4. Rabbit holes (resolved)

- *Is the server thread itself stuck?* Not with a client connected: it ends; only the wrapper
  waits on the wrong thread ([`research/01`](research/01-autoscaling-cluster-drain.md), probe 1).
  With no client ever connected it is stuck in its heart monitor's start-up phase (probe 2).
- *Does a relay hear the shutdown?* Only one with a site client or a held backlog; an idle relay
  never asks ([`research/02`](research/02-autoscaling-server-relays.md), probe and
  `UpstreamPuller.gate`).
- *Can an idle relay be ended without a relay release?* Yes, through the `retired` set, which every
  relay that speaks the topology protocol reads ([`research/02`](research/02-autoscaling-server-relays.md)).
- *Cherry-pick onto 2.9.0?* The touched regions of `cluster/remote.py` are unchanged since `2.9.0`
  (only the `output` parameter moved, elsewhere in the file); `cluster/topology.py`,
  `cluster/watch.py`, `core/topology.py`, `docs/_include/signals.rst` are unchanged. New tests go in
  a new file, `tests/test_autoscale_drain.py`.

## 5. Risks & open questions

- **C1, C2, C3, C4 (GOAL) are open for the foreman.** P4 is C1; P2 and P3's no-relay rule are C2;
  the wait in P1 step 2.2.7 is C3; the docs wording of the bound (2.6) is C4. Build P1 first
  either way.
- **R7 wording**: the bound in 2.6 adds "one relay heartbeat period" for C1 (a), which R7 does not
  name. If the foreman adopts C1 (a), amend R7 to name `relay.heartrate` (a GOAL edit at sign-off,
  not during build).
- **A retired relay's exit status** is expected to be 0 but was not checked; P4's test asserts it.
- **Log wording**: a retired relay logs that it was retired, as if superseded. Acceptable for
  2.9.1; a relay-side "server draining" message would be a relay change (out of scope).
- **SIGUSR2 to the cluster** stops it as SIGUSR1 does; clients are not interrupted (non-goal).
- **Probe and test hosts**: bind loopback (`-H 127.0.0.1`); a wildcard bind tells clients a host
  name that may not resolve in a sandbox.

## 6. Verification strategy

- **P1**: unit — `AutoScaler` with a fake actuator and `signal.RECEIVED` set (monkeypatched, as
  `tests/test_relay_fsm.py` does with `no_signal`) launches nothing and ends `signalled`, from each
  of INIT, WAIT, CHECK and SCALE. Integration — a child process runs `AutoScalingCluster` with
  `--launcher env`-style launch of real `hs client` on loopback, one short task, SIGUSR1 once it
  completes: exit status 0 within the bound, the client row `disconnected_at` set and `evicted`
  false, the launched process exited 0. CLI drive in a throwaway site, the research-01 probe.
- **P2**: integration — `-I 0`, no task, SIGUSR1: exit 0 within 10 s; and with a launched client
  that has `--delay-start` of a few seconds when the signal arrives: it registers, drains, the
  cluster exits 0.
- **P3**: unit — publisher signalled publishes nothing new. Integration — `hs server --autoscaling`
  with no relay, SIGUSR1: exit 0 within 10 s.
- **P4**: unit — DRAIN retires exactly the instances whose every identity has `clients == 0`, never
  part of an instance, version and entries unchanged. Integration — `hs server --autoscaling` with
  an idle `hs relay` (`--launcher true`, as `start_relay`), SIGUSR1 to the server: the relay exits 0,
  the server exits 0 within the bound (one relay heartbeat period plus 10 s).
- **Docs** (P1, P3, P4): `uv run sphinx-build -W docs docs/_build` in the phase that edits
  `signals.rst`; P4 also runs the whole drain test file.
- Every phase also runs `tests/test_autoscale.py`, `tests/test_autoscale_failed_launches.py`,
  `tests/test_topology_server.py` to hold the failed-launches and topology behaviour.

---

*Backing research: [`research/00-digest.md`](research/00-digest.md).*
