---
status: unshaped
kind: feature
appetite: big
target: unscheduled
lane: public
---

# A general event system, and plugins built on it (`hypershell.plugin`)

> **Candidate, not a contract.** `/hs-feature` promotes this into `spec/{slug}/GOAL.md`, where
> appetite, non-goals and R-IDs get negotiated. Do not copy it verbatim. Raised by the maintainer on
> 2026-11-29, in answer to `hypershell/hypershell-nextflow`'s asks for a task-start event and for
> waking the scheduler on submit (`DESIGN.md` items 2 and 3): rather than wire either in as a bespoke
> path, design one event system that provides both. Needs a deep design conversation before shaping.

## Problem

Things that happen in a run are visible only by polling the database or reading logs:

- A task's `start_time` reaches the database only with its result, so a caller cannot tell a
  running task from a queued one (plugin item 2, `exact-start-times`).
- A task inserted by another program waits up to `server.poll` before the scheduler sees it (plugin
  item 3, `attached-pickup-latency`).
- There is no supported place to attach behaviour (notify on failure, stage data at start, record
  metrics at stop) without forking HyperShell or wrapping its commands.

Each could be answered by its own mechanism; the maintainer wants one design instead.

## Outcome / vision

HyperShell emits named events at the points that matter, for example:
- tasks: submitted, scheduled, started, completed, failed, retried, cancelled;
- clients: started, connected, stopped, failed; zones and relays: up, down.

Code subscribes to them. Plugins are named packages under a namespace-only sub-package,
`hypershell.plugin` (so a separate distribution can install `hypershell.plugin.<name>`), and add
behaviour by subscribing. Configuration enables them. The plugin's two asks fall out of the design:
a start event that reaches the database when the task starts, and a submit event that wakes the
scheduler.

## Open questions (for the design conversation)

- Where events are raised and delivered: in-process on the server, client and relay; across
  processes (the queue, PostgreSQL `LISTEN/NOTIFY`, a touch file on SQLite); or both.
- Synchronous hooks versus queued delivery; what a slow or failing plugin may block.
- Which events must be durable (written to the database) and which are fire-and-forget.
- Cost at millions of tasks, and batching.
- Wire and schema changes (a start event from the client is a new message).
- Trust: plugins run with the process's privileges; how they are enabled and named in configuration.
- Relation to the `hypershell/hypershell-nextflow` bridge and `hypershell-mcp`, which today poll.

## Notes

- Related: `programmatic-interface`, `submitter-lease`, `progress-eta-surface`,
  `run-srun-semantics` (live output and status for `hs run`).
