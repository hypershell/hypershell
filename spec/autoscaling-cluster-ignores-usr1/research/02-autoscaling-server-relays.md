# 02 — `hs server --autoscaling` with relay sites, and the idle relay

Read and probed by the planning agent on 2026-11-29, `develop` `5ce43299`, macOS, SQLite.

## Probe

`hs server --autoscaling --no-tls -H 127.0.0.1 -p <port> -P 2` in a throwaway site, the key in
`HYPERSHELL_SERVER_AUTH`; one `hs relay` against it with its own site, `--launcher true` (its site
client exits at once, so the site never has one — the pattern of
`tests/test_relay_fsm.py::start_relay`). SIGUSR1 to the server 8 s after the relay registered.

- Server: `Signal interrupt (SIGUSR1)`, `Done (scheduler)`, `Finishing dispatch`,
  `Signaling clients (1 connected)`, `Disconnect requested (<relay identity>)`, then nothing. Alive
  25 s later; SIGTERM ended it.
- Relay: never logged a shutdown reply; it kept beating until the server was terminated, then
  went into its reconnect loop (`Lost connection to upstream … reconnecting (the site keeps
  running)`). A later SIGUSR1 to the relay drained it.

## Mechanism

- `AutoScalingServer.run_with_exceptions` (`cluster/topology.py:622-628`): untimed
  `publisher.join()` before `server.join()`. `TopologyPublisher` "never ends by itself" (its own
  docstring); WAIT sleeps 1 s and never reads the signal or the server. So even a server that has
  ended is not joined.
- Independently, the server does not end while a relay is connected and beating: the heart monitor
  reaches FINAL only with no beats. A relay leaves only by its final heartbeat (or eviction,
  `server.evict`, 600 s by default — and an idle relay keeps beating, so it is never evicted).
- A relay asks for work only for a zone with a site client or a held backlog
  (`relay/upstream.py`, `UpstreamPuller.gate`, about lines 490-530: `bound == 0` and no shutdown seen
  yet → `continue`). An idle relay therefore never sends a request, never receives the dispatcher's
  shutdown reply, and never ends. `tests/test_relay_fsm.py::test_relay_registers_its_identity_and_pulls_nothing_without_site_clients`
  pins "sends no request with no site client".
- A relay holding site clients does ask, is answered with a shutdown once its zone's staged rows are
  served, and ends "when pulling is over and the site has finished what it holds", with a final
  heartbeat (`relay/__init__.py`, `RelayThread` docstring).
- Zero relays ever connected: the same `startup_phase` wait as research 01, probe 2.

## The retirement path (candidate for C1(a))

- The topology carries `retired`, a set of upstream identities; `reply_text`
  (`core/topology.py:260-278`) adds `"retired": true` to a relay's reply when any of its identities
  is in it. The relay reads the topology after every beat (`relay.heartrate`, 10 s by default).
- A retired relay (`RelayThread.retire`, `relay/__init__.py:796-822`) stops its fleets' launches,
  its puller and its relay-local scheduler, hands back every task no site client received, and then
  finishes as at the end of any run: site clients run what they hold, results go back, and a final
  heartbeat ends its registration. Not yet confirmed: the relay's exit status after retirement
  (expected 0; the build phase checks it).
- `SiteRecord` (`core/topology.py`) holds, per identity, `clients` (site clients advertised on its
  last beat) and `instance` (one key per relay process). A relay process is idle when every
  identity of its instance advertises `clients == 0`. Retiring one identity retires the whole
  relay (the reply flag is per relay), so the rule must be per instance, never per identity.
- Relays able to speak to `hs server --autoscaling` all carry the topology and retirement protocol
  (2.9.0), so C1(a) needs no relay change and works with 2.9.0 relays.

## 2.9.0 divergence

`cluster/topology.py`, `core/topology.py`, `core/dispatch.py`, `server.py`: no change since
`2.9.0`. `relay/__init__.py` and `relay/site.py` changed on `develop` (captured output), but this
design does not touch them.
