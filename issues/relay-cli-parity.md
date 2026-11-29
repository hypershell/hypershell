---
status: unshaped
kind: feature
appetite: small
target: 2.10.0
lane: public
---

# `hs relay` should take the options its two roles share with `hs server` and `hs client`

> **Candidate, not a contract.** `/hs-feature` promotes this into `spec/{slug}/GOAL.md`, where
> appetite, non-goals and R-IDs get negotiated. Do not copy it verbatim. Raised by the maintainer on
> 2026-11-29, during review of `task-output-storage`.

## Problem

A relay is a server to its site clients and a client of its upstream server, but `hs relay` takes
only a handful of options (`-H/--upstream-host`, `-p/--upstream-port`, `--port`, `--bind`,
`--advertise`, `-N/--size`, `--zone`, `--launcher`, `--launcher-args`, `--remote-exe`, `--database`,
`--no-tls`, `--no-confirm`; on `develop` 1fc48a3f). Everything else can be set only in a
configuration file or by environment variable. Examples:

- Its site clients' task settings: `-W/--task-timeout`, `-S/--signalwait`, `-R/--ratelimit`,
  `-d/--delay-start`, `-T/--timeout`, `-C/--client-cores`, `-M/--client-memory`, `--monitor`, the
  bundle size and wait.
- Its server-side TLS files (`--tls-key`, `--tls-cert`, `--tls-ca`), which `hs server` and
  `hs client` take.

`task-output-storage` adds `--capture` and `-o/--output` to `hs relay`, under the maintainer's
direction of 2026-11-29: a relay is not to be denied an option its roles share. That is the first
case of the general rule this seed would apply across the whole command.

## Outcome / vision

Every option `hs server` or `hs client` takes that has a meaning for a relay is taken by `hs relay`
under the same name, unless a name is ambiguous between its two roles (for example `-H` and `-p`,
which already mean the upstream address). Configuration stays the recommended way to describe a
deployment, and the guides lean on it; the command line is not withheld.

## Sketch of the acceptance criteria

- **R1** — An audit SHALL list every `hs server` and `hs client` option with its meaning for a relay
  (upstream side, site side, or none) and the name `hs relay` gives it.
- **R2** — `hs relay` SHALL take each option with a meaning for it, mapped to the same key as the
  other commands. An option whose name would mean the other role SHALL get a name the maintainer
  approves.
- **R3** — Every new option is a CLI change and SHALL be approved by the maintainer
  (`AGENTS.md`, the CLI ruling of 2026-11-29) before it is built.
- **R4** — The relay's page and manual page SHALL document each option, under `versionadded`
  markers.

## Notes

- Related: `task-output-storage` (`--capture`, `-o` on `hs relay`), `client-server-version-alignment`,
  `cluster-relay-fanout`.
