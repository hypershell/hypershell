---
status: unshaped
kind: fix
appetite: small
target: 2.10.0
lane: public
---

# Tests fail, rather than skip, from the sdist or without an optional extra

> **Candidate, not a contract.** `/hs-feature` promotes this into `spec/{slug}/GOAL.md`, where
> appetite, non-goals and R-IDs get negotiated. Do not copy it verbatim.

## Problem

Running the suite from the PyPI sdist, as a packager does (the Homebrew assessment of 2026-11-30 ran
about 6,000 tests from the 2.9.0 sdist against the brewed site-packages), fails tests for reasons
that are not defects:

- **Repo files the sdist does not ship.** The sdist includes `src`, `share`, `docs` and `tests`
  (`pyproject.toml`, `[tool.hatch.build.targets.sdist]`) and by design leaves out `AGENTS.md`,
  `.agents/` and `spec/`. Tests read them anyway: `tests/test_bounded_docs.py` reads `AGENTS.md` and
  `.agents/factory/review-rubric.md`; `tests/test_factory_fsm.py` imports `_fsm` from
  `.agents/factory/bin` and reads its templates; `tests/test_retire_judge.py` and the other
  `*_judge.py` tests run judges under `spec/*/drive/`.
- **Optional extras.** Two tests need `croniter` (the `cron` extra) and fail without it, and
  `tests/test_relay_retire.py::test_hand_back_requeues_upstream_in_chunks_and_drops_what_it_handed`
  assumes UUIDv7 ordering, so it fails without the `uuid7` extra. The assessment confirmed each
  passes once the extra is installed.

## Why it was deferred

Found while assessing the Homebrew tap, outside any cycle; not user-facing.

## Outcome / vision

The suite run from the sdist, with any combination of extras, passes or skips with a reason; a
failure always means a defect.

## Sketch of the acceptance criteria

- **R1** — A test that reads a file outside the sdist SHALL skip, naming the file, when that file is
  absent, and SHALL still run in a checkout.
- **R2** — A test that needs an optional extra SHALL skip without it (`pytest.importorskip` or a
  marker), and a test whose assertion depends on UUIDv7 ordering SHALL either skip without the
  `uuid7` extra or stop depending on ordering.
- **R3** — CI SHALL keep running these tests in full (a checkout with all extras), so no coverage is
  lost; the sdist-hygiene rule (no `.agents/`, `spec/`) is unchanged.
- **R4** — A check SHALL run the suite from the built sdist without extras and find no failure
  caused by a missing file or extra.

## Notes

- Which two `croniter` tests: identify while shaping (the assessment names them only by
  dependency; `tests/test_logging.py` holds the `croniter` cases).
- Startup timeouts under 8-way parallel load seen in the same run are separate and not part of this
  seed.
- Related: `issues/homebrew-release-actions.md`; the tap assessment of 2026-11-30.
- Requested by: the maintainer (directive, 2026-12-01).
