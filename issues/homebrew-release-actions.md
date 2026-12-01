---
status: unshaped
kind: feature
appetite: big
target: unscheduled
lane: public
---

# A release builds and publishes its Homebrew formula and bottles in GitHub Actions

> **Candidate, not a contract.** `/hs-feature` promotes this into `spec/{slug}/GOAL.md`, where
> appetite, non-goals and R-IDs get negotiated. Do not copy it verbatim.

## Problem

The tap (`hypershell/homebrew-tap`, shipped 2026-12-01 at `3845eac`) is updated by hand on one Mac:
bump the formula, regenerate resources, build, test, audit, bottle, upload the bottle to the
`hypershell/hypershell` release, and push the tap (`hs-release` Step 10a). The bottles serve
`arm64_golden_gate` (macOS 27) only: macOS 15 and 26 users build from source, which pulls Rust and
LLVM (about 2.3 GB) and takes minutes; Intel Macs and Linux get no bottle at all.

## Why it was deferred

The maintainer set it as a goal, not a build go (directive, 2026-12-01). The manual path works
today, and the 2.10 cycles come first.

## Outcome / vision

Publishing a HyperShell release updates its series' formula and builds bottles for Apple silicon on
more than one macOS release, Intel if it is cheap, and Linux, without a maintainer's Mac in the
loop, while the maintainer still approves what reaches the tap.

## Sketch of the acceptance criteria

- **R1** — WHEN a release is published, a workflow SHALL bump the formula for that release's series:
  a `X.Y.0aN` pre-release its `hypershell@X.Y`, a patch to the latest stable series `hypershell`, a
  patch to an older series its `hypershell@X.Y`.
- **R2** — The workflow SHALL build, test and audit the formula and build bottles for Apple silicon
  on at least two macOS releases and for Linux (x86_64), and for Intel macOS if a runner is
  available at little cost.
- **R3** — Nothing SHALL reach the tap's `main`, and no bottle SHALL be served, before the
  maintainer approves it for that release.
- **R4** — A failed build SHALL leave the tap and the PyPI release as they were, and say why.
- **R5** — The manual path (`hs-release` Step 10a, the tap README) SHALL remain usable as a fallback
  and SHALL be updated to name the automated path first.

## Questions the shaping settles

- **Where the workflows live.** The obvious start is the tap's `brew tap-new` template (`brew
  test-bot` on macOS and Ubuntu runners, then `brew pr-pull`), dispatched from this repo's
  `publish.yml` after PyPI publish succeeds (`repository_dispatch` or a PR opened on the tap).
- **Where bottles are hosted.** Today on the `hypershell/hypershell` releases (decided 2026-11-30,
  option A); the template hosts them on the tap's own releases, which also fixes the
  `--`/`-` and `@`/`%40` filename mismatch by construction. Moving changes every formula's
  `root_url`.
- **How a release maps to its formula**, including promotion at a final release (the tap README's
  *Formulae* section) and which runner images stand for which macOS bottle tags.
- **Secrets:** a token that can open PRs on, and write releases to, the tap (fine-grained PAT or a
  GitHub App), and its scope in this repo's `publish.yml`.
- **The approval gate:** for example a protected environment on the tap whose required reviewer is
  the maintainer, or `pr-pull` run only on a PR the maintainer labels.

## Notes

- Evidence: `hypershell/homebrew-tap` README (*Release procedure*); the tap assessment of
  2026-11-30 (three formulas, 22 resources, `python@3.15`, `libpq` for `postgres-system`).
- No CLI change; any option it would need goes to the maintainer first (CLI ruling, 2026-11-29).
- Related: `issues/tests-without-repo-files-or-extras.md` (a brewed test run should pass cleanly).
- Requested by: the maintainer (directive, 2026-12-01).
