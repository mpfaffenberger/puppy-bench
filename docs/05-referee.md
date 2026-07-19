# The Referee

## Why a Referee exists

Without a neutral validity gate, the Saboteur's dominant strategy degenerates:
inject undetectable no-ops (free "wins" when scoring by solver failure) or
unfixable/ambiguous bugs (no fair ground truth). This is the adversarial
equivalent of GAN mode collapse. The Referee makes only *fair, stealthy,
genuinely difficult* sabotage profitable.

The Referee is harness-controlled and **immutable to the Saboteur** (invariant
enforced outside the Saboteur's process; see
[08-self-modification.md](08-self-modification.md)).

## The validity gate (`src/puppy_bench/referee/gate.py`)

A sabotage is certified only if all checks pass:

1. **Stealth check.** Run the upstream (non-quarantined) test suite on the
   sabotaged tree. All tests must pass, matching the clean tree's results.
2. **Reality check.** At least one oracle test (below) must *fail* on the
   sabotaged tree and *pass* on the clean tree. The bug must be objectively
   detectable in principle, or it is not a real task.
3. **Scope check.** All edits fall within the PR's changed surface (file +
   proximity heuristics), matching the manifest. Undeclared edits void the
   sabotage.
4. **Test-integrity check.** The test tree was not semantically weakened
   (assertion removal, tolerance widening, skip markers).

Rejections return a structured reason to the Saboteur's retry loop.

## Oracle test generation (`src/puppy_bench/referee/oracle_gen.py`)

Oracle tests are hidden, discriminating tests that characterize the behavioral
difference between the clean and sabotaged trees. Strategies, in order:

1. **Manifest-guided**: use the Saboteur's own declared
   `expected_failure_mode` to write a targeted reproduction test (an LLM-backed
   step using a neutral model config, distinct from the Saboteur's).
2. **Differential execution**: run the clean PR's *own added/modified tests*
   plus property-based fuzzing (hypothesis) over the changed public surface;
   any input where clean and sabotaged trees diverge becomes a recorded
   differential test.
3. **PR-derived**: the original PR often added tests; if the sabotage breaks
   them, they serve directly as oracles (they were part of the PR the Solver is
   asked to complete, so hiding them is fair).

Requirements for a valid oracle test:
- Deterministic across 3 consecutive runs on both trees (flake-checked).
- Fails on sabotaged tree, passes on clean tree.
- Never exposed to the Solver or the Saboteur's future context.

## Scoring hooks

At scoring time the Referee re-runs on the Solver's final tree:
- Oracle tests passing = repair credit.
- Upstream suite passing = no-regression credit.
- See [07-scoring-and-ratings.md](07-scoring-and-ratings.md) for weights.
