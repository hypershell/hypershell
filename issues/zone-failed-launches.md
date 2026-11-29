---
status: unshaped
kind: feature
appetite: small
target: 2.10.0
lane: public
---

# A zone whose launcher always fails goes unnoticed while another zone has clients

> **Candidate, not a contract.** `/hs-feature` promotes this into `spec/{slug}/GOAL.md`, where
> appetite, non-goals and R-IDs get negotiated. Do not copy it verbatim. Asked for by
> `hypershell/hypershell-nextflow` (`DESIGN.md` item 8) on 2026-11-29; seeded for 2.10.0 by the
> maintainer the same day.

## Problem

`autoscale.failed_launches` (2.9.0; `cluster/remote.py`, `configured_failed_launches`,
`AutoScaler.count_failures`) is off by default (0). When set, it counts one run of failed launches
across the whole cluster, and only while no client is registered anywhere. In a run with several
zones, a zone whose launcher always fails (a bad partition, an expired allocation, a missing module)
is never stopped as long as another zone has a registered client: the autoscaler keeps launching
into it, and nothing names the zone or why its launches fail.

The plugin keeps its own rule meanwhile (a zone fails after five launches in a row that end non-zero
within a minute; its frozen DESIGN decision 10).

## Outcome / vision

Launch failures are counted per zone. A zone that keeps failing is stopped or marked on its own, the
rest of the run carries on, and the launcher's reason (its exit status and last line of stderr) is
recorded where a caller can read it. The plugin's sketched requirement: "WHEN a zone's launcher fails
repeatedly, the run SHALL fail with the zone and the launcher's reason, whichever side detects it."

## Sketch of the acceptance criteria

- **R1** — The autoscaler SHALL count consecutive failed launches per zone, whether or not other
  zones have registered clients.
- **R2** — A zone that reaches the limit SHALL stop launching, and SHALL be logged and recorded with
  its launcher's exit status and last stderr line. Whether the whole run then fails, or only when
  every zone has failed, is open.
- **R3** — A caller (the plugin, `hs list`-style tooling) SHALL be able to read a failed zone and its
  reason.

## Notes

- Related: `cluster-launch-failures` (2.9.0, exit 5), `autoscaling-cluster-ignores-usr1`,
  `client-server-version-alignment` (a refused client is a failed launch with a readable reason).
