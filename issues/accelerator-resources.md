---
status: unshaped
kind: feature
appetite: big
target: unscheduled
lane: public
---

# GPUs and other accelerators as resources, in fractional slots like cores and memory

> **Candidate, not a contract.** `/hs-feature` promotes this into `spec/{slug}/GOAL.md`, where
> appetite, non-goals and R-IDs get negotiated. Do not copy it verbatim. Asked for by
> `hypershell/hypershell-nextflow` (`DESIGN.md` item 5) on 2026-11-29; the maintainer had planned the
> same, as fractional slots tracked the way CPU count and memory are.

## Problem

A task can declare cores and memory (`-c/--task-cores`, `-m/--task-memory`; a client's capacity by
`-C/--client-cores`, `-M/--client-memory`; `core/resource.py`), and a client admits a task only when
it fits. Accelerators have no such accounting. A task that needs a GPU today infers a device from
`TASK_SLOT` and `TASK_SLOT_COUNT` itself (the comment in `client.py` `task_env`), which is wrong
whenever executors and devices do not match one to one, and nothing stops two tasks sharing a device
that cannot be shared.

## Outcome / vision

A client knows its accelerators (GPU, XPU, TPU and the like) by kind and count, detected or
configured. A task declares what it needs, including a fraction of a device (`0.5` of a GPU, so two
such tasks share one). The client admits tasks by that count as it does cores and memory, binds each
task to its devices (`CUDA_VISIBLE_DEVICES`, `ZE_AFFINITY_MASK`, `ROCR_VISIBLE_DEVICES`, ...), and
releases them when the task ends.

## Open questions

- Detection versus configuration; which vendors' visibility variables.
- How fractions bind: devices shared by fraction, or MIG/MPS-style partitions.
- How it reaches tasks submitted with `-t` tags or `# HYPERSHELL:` directives, and the server-side
  scheduling the plugin needs.

## Notes

- Related: `stance-declared-resource-accounting` (the settled stance on declared resources; read it
  first), `client-takes-unstartable-work`, `head-of-line-blocking`.
