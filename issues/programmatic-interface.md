---
status: unshaped
kind: feature
appetite: big
target: unscheduled
lane: public
---

# A documented programmatic interface: submit returning ids, status, cancel

> **Candidate, not a contract.** `/hs-feature` promotes this into `spec/{slug}/GOAL.md`, where
> appetite, non-goals and R-IDs get negotiated. Do not copy it verbatim. Asked for by
> `hypershell/hypershell-nextflow` (`DESIGN.md` item 4, plugin seed `bridge-over-public-api`) on
> 2026-11-29.

## Problem

Programs that drive HyperShell (the plugin's `bridge.py`, `hypershell-mcp`'s backend, agents) each
reach into `hypershell.data` and the model directly to submit tasks and get their ids, read status by
id, and cancel by id. Those internals carry no compatibility promise, so every such program pins a
release and breaks on changes it cannot see coming.

## Outcome / vision

One documented, versioned interface for the three operations: submit (returning the new ids), status
of given ids, and cancel of given ids (conditionally, never overwriting a landed result). Either a
Python API with a stated compatibility promise, or a JSON-lines `hs` command a program can drive, or
both.

## Open questions

- Python API, a JSON-lines command, or both; how it is versioned.
- Whether it talks to the database (as the bridge does) or to the server.
- How it relates to the `event-system` seed (status by subscription instead of polling).

## Notes

- Related: `cancel-all-conditional` (the conditional cancel this would expose), `submitter-lease`,
  `event-system`.
