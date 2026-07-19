# puppy-bench: Overview & Philosophy

## What is this?

**puppy-bench** is an adversarial, self-hardening software engineering benchmark.
Instead of a static dataset of tasks with fixed tests (which inevitably leaks into
training data and gets benchmaxxed), puppy-bench pits two agents against each other
in a GAN-inspired arms race:

- **The Saboteur**  — sources a real, *recent* pull-request/issue pair from a
  popular open-source repository, then injects subtle, hard-to-detect bugs into the
  PR's changes. Ideally the repo's existing test suite still passes.
- **The Solver**  — the model/harness under evaluation. It receives the sabotaged
  workspace plus the original issue context and must detect and repair the broken PR.

When the Solver wins, the Saboteur earns a metered **self-modification budget**
(prompt/tooling/code edits, character-capped) and evolves. Losses fund learning.
The benchmark gets harder over time, automatically, in response to exactly the
capabilities that beat it.

## Why this design resists benchmaxxing

1. **Freshness window**: tasks are mined from PRs merged in the last 30–60 days —
   after most frontier models' training cutoffs, and regenerated per eval run.
   There is no fixed dataset to memorize.
2. **Perturbation breaks memorization**: even if a model has seen the original PR,
   the Saboteur's injected bugs (and optional cosmetic perturbation of clean code)
   mean the memorized text is not the answer.
3. **Moving-target difficulty with calibrated ratings**: raw pass-rate is
   meaningless when the adversary evolves, so we score matches with a
   TrueSkill/Elo-style rating system where both Solvers *and Saboteur generations*
   carry ratings. Anchor solvers calibrate drift across time windows.
   See [07-scoring-and-ratings.md](07-scoring-and-ratings.md).
4. **A Referee keeps the game fair**: sabotage only counts if it is stealthy
   (existing tests pass), real (objectively detectable in principle), and in-scope.
   This prevents the adversarial equivalent of GAN mode collapse.
   See [05-referee.md](05-referee.md).

## Core loop (one "match")

```
mine PR/issue pair (recent, popular repo)
        │
        ▼
snapshot repo at PR merge-base ── strip .git ── fresh git init
        │
        ▼
apply PR diff as uncommitted changes
        │
        ▼
Saboteur injects subtle bugs ──► SabotageManifest (secret)
        │
        ▼
Referee validity gate (stealthy? real? in-scope?) ── reject → retry
        │
        ▼
Solver attempts detection + repair (sandboxed)
        │
        ▼
Score: detection / repair / no-regression / precision
        │
        ▼
Update ratings ── credit Saboteur self-mod budget on loss
        │
        ▼
Saboteur self-reflection (telemetry-aware) ── self-modification (budgeted)
```

## Naming

| Role | Name |
|---|---|
| Adversary / proctor / bug injector | **Saboteur** |
| Evaluated model or harness | **Solver** |
| Neutral validity + oracle-test component | **Referee** |

## Document index

| Doc | Contents |
|---|---|
| [01-architecture.md](01-architecture.md) | System components, data flow, tech stack |
| [02-task-sourcing.md](02-task-sourcing.md) | GitHub mining + snapshot construction |
| [03-sandbox.md](03-sandbox.md) | Docker runtime, env detection, test running |
| [04-saboteur.md](04-saboteur.md) | Saboteur agent design & sabotage manifest |
| [05-referee.md](05-referee.md) | Validity gate & oracle test generation |
| [06-solver-harness.md](06-solver-harness.md) | Solver adapter protocol |
| [07-scoring-and-ratings.md](07-scoring-and-ratings.md) | Layered scoring, TrueSkill, leaderboards |
| [08-self-modification.md](08-self-modification.md) | Budget economy, lineage, guardrails |
| [09-observability.md](09-observability.md) | Logfire telemetry & analysis |
| [10-roadmap.md](10-roadmap.md) | Build phases and estimates |
| [11-threat-model.md](11-threat-model.md) | Gaming vectors & mitigations |
