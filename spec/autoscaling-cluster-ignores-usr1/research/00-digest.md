# 00 — Digest

Research was done by the planning agent itself, sequentially (two briefs), because the change
touches `cluster/remote.py`, a high-blast-radius file: [`01`](01-autoscaling-cluster-drain.md)
covers the cluster, [`02`](02-autoscaling-server-relays.md) the server and its relays. Both were
grounded by probes on `develop` `5ce43299`.

## Findings

1. **Three things hold a signalled process up, not one.** (a) The wrappers wait on a machine that
   never ends by itself (the autoscaler; the topology publisher) before they wait on the server.
   (b) A server whose heart monitor never received a heartbeat never ends after scheduling stops.
   (c) A relay with no site client never asks for work, so it never hears the shutdown and keeps
   the server's heart monitor waiting.
2. Once (a) is fixed, a cluster whose client was connected ends as soon as the server does: the
   server side already drains correctly (probe 01-1: client disconnected, not evicted, exit 0).
3. The relay already has the rule (b) needs: stop a server whose heart monitor is still in
   `startup_phase` outright (`RelayThread.stop_site`).
4. The topology's `retired` set is an existing, 2.9.0-compatible way to make a relay end without a
   request; it has to be applied per relay instance.

## Decisions (each traced in PLAN)

- **D1** — The autoscaler polls the signal in its own states and ends (FINAL) on it, recording why
  (`signalled`), so nothing is launched after it (R1). No `reset_signal()`.
- **D2** — Both wrappers join in bounded steps while both their machine and their server live; once
  the server has ended they stop the machine; then they join the server (R3).
- **D3** — No-client rule in the wrappers, not the heart monitor (C2 proposal (a)): after the
  signal, once the machine is halted, no launched client process is still running and the heart
  monitor is still in `startup_phase`, stop the server (R4). Plain `hs server` is unchanged.
- **D4** — The cluster waits for every launched client process still running once the server has
  ended, in bounded steps up to a fixed internal wait, warning by pid for any still running; it
  never kills one (C3 proposal; R3, R5).
- **D5** — The publisher polls the signal; from then on it publishes no new entries, and at each
  period republishes the last topology with every idle relay instance added to `retired` (C1
  proposal (a); R2, R6).
- **D6** — The drain bound (R7) is stated in `docs/_include/signals.rst`, with
  `.. versionchanged:: 2.9.1`.
