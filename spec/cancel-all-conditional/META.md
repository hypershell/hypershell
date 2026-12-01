# META — `Task.cancel_all` leaves a completed task as it is

> **Harness feedback log** for this feature — the producer artifact of the factory's self-improvement
> loop. Written by the lifecycle skills (`hs-feature` / `hs-plan` / `hs-build` / `hs-review`) when the
> **skillset itself** costs something; read by `hs-publish` (surfaced in the PR) and applied by
> `/hs-harness`. This file is **orthogonal** to the `GOAL → PLAN → TECH → REVIEW` spine — it is about
> the *toolchain*, not the feature — and is retained on merge like the rest of `spec/autoscaling-cluster-ignores-usr1/`.
>
> **Silence is the default.** The bar for a finding is one test: *was this the **skill's** fault — not
> mine, not the task's?* A merely-hard task, a self-inflicted error, or a one-off content/code issue
> (that belongs in `GOAL.md` / `REVIEW.md`) is **not** a finding. The blind `hs-review` correctness
> reviewer never reads this file — it would leak author intent.

- **slug:** cancel-all-conditional

## Friction findings

Zero or more findings, appended below — each a markdown **section** so appending is a low-corruption
operation and a stdlib parser reads them (`uv run python .agents/factory/bin/meta_status.py
spec/autoscaling-cluster-ignores-usr1/META.md`). Skills always write `status=open`; only `/hs-harness` flips it. `target` is a
best-guess file with **no line number** (re-derive the exact edit at apply time to avoid staleness). If
an equivalent finding already exists, append "· seen again" to its title instead of duplicating —
recurrence is signal, not bloat.

Field enums — `severity`: `high` (a safety / gate / correctness gap) `| medium | low`; `category`:
`instruction | steering | tooling | template | missing-guidance`; `status`: `open` (written by skills)
`| applied | rejected | deferred` (written by `/hs-harness`).

Schema (copy one block per finding, appending it **after** this fence — the fence is illustrative and
is skipped by the parser):

```markdown
## F1 — <one-line title of the skillset problem>
`origin=<skill>:<step> severity=<high|medium|low> category=<instruction|steering|tooling|template|missing-guidance> status=open target=<best-guess file>`
- **What happened:** <what the skill made you do, or fail to do>.
- **Skill cause:** <why this is the instructions' fault — not yours, not the task's>.
- **Recommended fix:** <the concrete change to the skill / template / script>.
- **Confidence:** <high|med|low> · **Effort:** <small|medium|large>
```

<!-- Real findings are appended below this line by the lifecycle skills. -->

## F1 — No state for a question left open under delegated GOAL sign-off · seen again
`origin=hs-feature:step-4 severity=low category=missing-guidance status=open target=.agents/skills/hs-feature/SKILL.md`
- **What happened:** GOAL sign-off was delegated to the foreman, who asked for open questions to be recorded as questions still to answer, and for `/hs-plan` to run in the same pass. The skill offers only a resolved Clarification or a `[NEEDS CLARIFICATION]` marker, which blocks `/hs-plan`; seen first in `autoscaling-cluster-ignores-usr1` the same day; the open questions had to be written as "Open (foreman)" entries with a proposal, outside both forms.
- **Skill cause:** hs-feature and hs-plan assume the human answering shaping questions is present before planning; there is no defined form for "open, plan to the proposal, answer before `/hs-build`".
- **Recommended fix:** name a third Clarification form (open, with a proposal, gating `/hs-build` rather than `/hs-plan`), and have hs-plan keep each such item's work in its own phase.
- **Confidence:** med · **Effort:** small
