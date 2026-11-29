# 01 — Why an autoscaling `hs cluster` outlives SIGUSR1

Read and probed by the planning agent on 2026-11-29, `develop` `5ce43299`, macOS, SQLite, a
throwaway site (`.agents/factory/bin/temp_site.sh`). Probe scripts were scratch, not committed.

## Probes

1. `hs cluster --forever --autoscaling dynamic -P 2 -I 1 -X 0 -Y 1 --launcher env -T 300 -w 1
   -H 127.0.0.1 -p <port>`; two `sleep 1` tasks by `hs submit`; SIGUSR1 once both completed.
   - Server side, in order: `Signal interrupt (SIGUSR1)`, `Done (scheduler)`, `Finishing dispatch`,
     client `Disconnect received` … `Done`, `Signaling clients (0 connected)`, `Done (heartbeat)`,
     `Done (receiver)`, `Done (confirm)`, server `Done`, then `Autoscale client disconnected (<pid>)`
     (the launched client exited 0).
   - The client's row: `disconnected_at` set, `evicted` false.
   - The process kept running autoscale checks (`clients: 0/0, tasks: 0`) and was alive 30 s after
     the signal; SIGTERM ended it (143).
   - **So the server thread does end. What holds the process is the autoscaler.**
2. Same command with `-I 0` and no task (no client ever connected); SIGUSR1 at 6 s.
   - `Signal interrupt`, `Done (scheduler)`, `Finishing dispatch`, and nothing more: the **server
     thread itself never ends**. Alive 30 s later; SIGTERM ended it.

(A first attempt without `-H 127.0.0.1` bound `0.0.0.0` and told clients to dial this host's name,
which did not resolve in the sandbox; the clients exited 5 and the cluster stopped on
`autoscale.failed_launches`. Unrelated to this fix; probes and tests must bind loopback.)

## Mechanism

- `AutoScalingCluster.run_with_exceptions` (`cluster/remote.py:1066-1083`): `server.start()`,
  `wait_scheduling()`, `autoscaler.start()`, then an untimed `autoscaler.join()`. Only after the
  autoscaler ends does it reach `server.join()`.
- `AutoScaler` (`cluster/remote.py:424-735`) loops WAIT (1 s sleeps) → CHECK → CHECK_FIXED /
  CHECK_DYNAMIC → SCALE → WAIT. It ends only through FINAL, reached from `wait()` outside STEADY or
  from `check()` when `count_failures` sets `exhausted`, or through `halt()` (`stop()`). Nothing in it
  reads `check_signal()` or the server's liveness. `invariants.md` §5: the FSM does not poll signals;
  a state sees one only if it polls.
- After the signal the scheduler ends (`server.py:283-285`, `load_bundle` → FINAL). With no client
  connected and tasks in the database, `check_zones` would still find work and launch a client:
  R1 needs the autoscaler to stop on the signal itself, not only once the server has ended.
- Probe 2: `HeartMonitor.switch_mode` (`server.py:1039-1052`) returns NEXT while `startup_phase`
  (no heartbeat ever received), so `FINAL` (`not beats and scheduler_done`) is never reached. The
  relay solves the same case for its relay-local server: `RelayThread.stop_site`
  (`relay/__init__.py:785-786`) stops a server whose heart monitor is still in `startup_phase`
  outright ("No site client ever connected").
- `RemoteCluster` (`cluster/remote.py:337-344`) joins only the server and, through
  `cluster/watch.py::watch_launched` (`:225-228`), waits for every launched process still running
  once the server ends. The autoscaling cluster does not wait for its launched processes at all.
- The `exhausted` path (`autoscale.failed_launches`) already shows the shape of an exit the
  cluster makes on its own: halt the autoscaler, `server.stop(wait=True, leave_input=True)`.

## Constraints that bind the design

- `signal.RECEIVED` is sticky; never `reset_signal()` (§8). Read it with `check_signal()`.
- `Thread.stop()` overrides call `machine.halt()` before `super().stop()` (§5);
  `AutoScalerThread.stop` already does.
- The autoscaler never terminates clients (§11). A launched client still running is waited on, not
  killed.
- `join_waking` (`core/thread.py:63`) steps of `WAKE_INTERVAL` (0.5 s) keep the main thread able to
  run the handler; a new wait loop in the cluster thread should join in bounded steps as well.

## 2.9.0 divergence

`git diff 2.9.0 develop -- src/hypershell/cluster/remote.py`: only the `output` parameter
(`RemoteCluster` and `AutoScalingCluster` docstrings, signatures, and the `build`/`client_launch`
calls, around lines 198-330 and 869-1047). `AutoScaler` (424-735) and
`AutoScalingCluster.run_with_exceptions`/`stop` (1066-1091) are identical to 2.9.0 apart from line
offsets. `cluster/watch.py`, `server.py`, `core/thread.py`: no change since 2.9.0.
