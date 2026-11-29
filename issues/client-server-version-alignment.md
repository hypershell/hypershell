---
status: unshaped
kind: feature
appetite: small
target: 2.10.0
lane: public
---

# A client of another minor release should be refused at connect, not run silently

> **Candidate, not a contract.** `/hs-feature` promotes this into `spec/{slug}/GOAL.md`, where
> appetite, non-goals and R-IDs get negotiated. Do not copy it verbatim. Raised by the maintainer on
> 2026-11-29, during review of `task-output-storage`, and planned as the next cycle after it.

## Problem

A server or relay accepts any client that speaks the current work-request protocol, whatever its
release. `PROTOCOL` (`core/queue.py`) is sent at connect (`_get_scheduled(PROTOCOL)`, refused with
`ClientTooOld` otherwise) and in the client's hello (`client.py:247`, `relay/upstream.py:284`), but
the protocol number changes only when the wire changes. So a 2.10 server serves a 2.9 client, which
does not know the features the run asks for and does not say so:

- A setting or environment variable the older client does not know is ignored, so for example a
  `task.output` destination is dropped and output stays on the node.
- Behaviour that changed between minor releases (defaults, task environment, capture layout)
  differs across the fleet of one run, with nothing in the logs.

Retiring the launch option floor (maintainer, 2026-11-29) makes an unknown command-line option fail
loudly at launch. This seed closes the rest of the gap at connect.

## Outcome / vision

The client and the server (or relay, on each side) state their release at connect. A different
major or minor release is refused at once with a one-line error naming both releases; a different
patch release connects with one WARNING on each side naming both releases.

## Sketch of the acceptance criteria

- **R1** — A client SHALL send its release at connect, and a server or relay SHALL refuse a client
  of another major or minor release before it is handed work, with an error naming both releases.
- **R2** — A client of the same minor release and another patch release SHALL connect, and each
  side SHALL log one WARNING naming both releases.
- **R3** — A relay SHALL apply the rule on both sides: to its site clients, and as a client of its
  upstream server.
- **R4** — Pre-release releases (`aN`, `bN`, `rcN`) SHALL compare by their release, so that
  `2.10.0a1` and `2.10.0a3` count as the same minor release. Whether alphas warn like patches is
  open.
- **R5** — A refused client SHALL exit with a distinct status, and `hs cluster` SHALL report the
  refusal (it already exits 5 when every launched client is gone).

## Open questions

- Where the release travels: a new argument beside `PROTOCOL` in `_get_scheduled`, or the JSON
  hello. Either changes the wire, so a 2.9 client must still fail cleanly, as it does today with
  `ClientTooOld` or `QueueVersionError`.
- Whether `hs submit --queue`, `hs run` and the other queue users fall under the same rule.
- How it interacts with `PROTOCOL`: keep both, or let the release check replace the protocol
  number.

## Notes

- `hypershell/hypershell-nextflow` (board, 2026-11-29): its managed mode launches `hs client`
  through the user's launcher with whatever HyperShell the node has, so a refused client must look
  like a failed launch with a readable reason: a non-zero exit and one stderr line naming both
  releases. A patch-level mismatch still connects.

- Related: `cluster-launch-failures` (exit 5), `relay-cli-parity`, `task-output-storage` (the CLI
  ruling of 2026-11-29 in `AGENTS.md`).
- An interface change, so it goes to a minor release (ROADMAP, Target).
