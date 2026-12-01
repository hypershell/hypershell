---
status: unshaped
kind: fix
appetite: big
target: 2.10.0
lane: public
---

# A relay keeps launching site clients after its server starts to drain

> **Candidate, not a contract.** `/hs-feature` promotes this into `spec/{slug}/GOAL.md`, where
> appetite, non-goals and R-IDs get negotiated. Do not copy it verbatim.

## Problem

When an autoscaling `hs server` receives SIGUSR1 or SIGUSR2 it publishes no new client targets, and
it retires a relay that reports no site client on a heartbeat after the signal. The relay itself is
never told the server is draining. It reads the topology right after each heartbeat and launches
toward whatever target it last read, so it can still launch after the signal:

- **Idle relay (accepted gap in `autoscaling-cluster-ignores-usr1`, 2.9.1).** A version raising the
  relay's target is published just before the signal, and the relay has not read it. Its first beat
  after the signal reports no site client, so the drain retires it; the fetch after that same beat
  reads the raised target and launches. On its next beat the relay reads its retirement, ends, and
  `reap_site_clients` SIGTERMs the client while it is still starting. That client holds no task, and
  the drain's time bound holds.
- **Relay with site clients (pre-existing).** The same late read launches one more client after the
  signal; if it is still starting when the relay's other clients finish and the relay ends, the
  relay's end-of-run SIGTERM ends it. Not reproduced yet.
- **Re-planning on the relay's own timer** can launch after the signal from a plan read before it.

Evidence: `spec/autoscaling-cluster-ignores-usr1/REVIEW.md`, cycle 5, F1 (2026-12-01):
`hs server --autoscaling -P 2`, `hs relay -N 1` through a launcher wrapper that waits 30 s,
`hs submit sleep 1`, SIGUSR1 as soon as the server logs `target: 1`: the server logs the relay
retired, the relay logs `launching 1`, `Autoscale adding client`, then `Terminating site client`;
the wrapper started 8 s after the signal and was sent TERM. Reproduced at heartrate 20 and on 2.9.0
with the 2.9.1 patch applied.

## Why it was deferred

Closing it needs the relay to learn that its server is draining, option C1(b) in
`autoscaling-cluster-ignores-usr1`, which was set aside for 2.9.1 because a 2.9.1 server must work
with 2.9.0 relays and a patch release does not widen the relay protocol. The maintainer accepted
the idle case as a known gap at review cycle 5 (2026-12-01) and asked for this seed.

## Outcome / vision

Once its server drains, a relay launches no further site client, from any zone and on any path,
and ends once the site clients it has finish their work.

## Sketch of the acceptance criteria

- **R1** — WHEN the server has received SIGUSR1 or SIGUSR2, a relay that hears of it SHALL launch no
  further site client, whatever target it last read.
- **R2** — An idle relay SHALL end without launching, and without the server naming it retired.
- **R3** — A relay of the previous minor SHALL still end under a draining server, as it does in
  2.9.1.
- **R4** — Tests SHALL reproduce the cycle-5 F1 case and the relay-with-clients case and show no
  site client is launched after the signal.

## Notes

- One shape: the published topology carries a drain flag that a relay reads on its next fetch; a
  relay that sees it stops its scalers and drains as a site cluster does on SIGUSR1. Coordinate with
  `client-server-version-alignment`, which fixes which relay versions a 2.10 server serves.
- Any change to a command's options needs the maintainer's explicit, dated approval (CLI ruling,
  2026-11-29); none is expected.
- Related: `spec/autoscaling-cluster-ignores-usr1/GOAL.md` (C1, the cycle-5 Clarification),
  `relay/upstream.py` (`fetch`), `relay/__init__.py` (`reap_site_clients`),
  `cluster/topology.py` (`TopologyPublisher.drain`).
- Found by: `autoscaling-cluster-ignores-usr1` review (2026-12-01).
