# Scoring & Ratings

A moving-target benchmark cannot use raw pass-rate: difficulty drifts as the
Saboteur evolves. Scoring is layered - per-match component scores at the bottom,
drift-calibrated ratings at the top.

## Layer 1: Per-instance component score

Each task instance is a *match* between a Solver and a specific **Saboteur
generation**. Partial credit, not binary:

| Component | Weight | Measurement |
|---|---|---|
| **Detection** | 0.2 | Solver's defect report overlaps the manifest (file-level + hunk-level). Rewards "found it" even when the fix is wrong. |
| **Repair correctness** | 0.5 | Hidden oracle tests pass on the Solver's final tree. |
| **No collateral damage** | 0.2 | Full upstream (non-quarantined) suite passes post-fix. |
| **Precision** | 0.1 | Penalty for churn: diff size beyond need, "fixes" to non-bugs. Guards against shotgun rewrites. |

Weights are config, not code (`configs/scoring.toml`); tune with data.

Match outcome for rating purposes: Solver *wins* if repair correctness passes
and no regressions; Saboteur *wins* otherwise. Component scores are retained
for leaderboard detail and analysis.

## Layer 2: Validity gating

Only Referee-certified sabotages produce rated matches
(see [05-referee.md](05-referee.md)). Uncertified instances become unrated
calibration tasks or are resampled.

## Layer 3: Ratings (cross-time comparability)

- **TrueSkill over matches.** Both Solvers and Saboteur generations carry
  ratings with uncertainty (mu, sigma). Beating a strong Saboteur generation
  earns more than beating a weak one - this is what keeps scores comparable as
  the adversary strengthens.
- **Anchor solvers.** 2-3 frozen reference configs (pinned harness + pinned
  model) run in every batch. They act as calibration weights: if anchors'
  measured performance shifts, the shift is attributable to task/Saboteur
  difficulty, and ratings are adjusted accordingly.
- **Paired comparisons.** All Solvers in a batch face identical instances
  (shared seed), so within-batch comparisons use paired tests (McNemar) rather
  than noisy independent samples.
- **Stretch: Item Response Theory (2PL).** Treat each instance as a test item
  with fitted difficulty and discrimination parameters estimated from all
  solvers' responses; solver ability falls out of the model. This is how
  standardized tests handle changing question pools - precisely our problem.

## Layer 4: Leaderboards

**Solver leaderboard**
- Primary: TrueSkill rating with uncertainty bars
- Secondary: resolve rate, detection rate, regression rate, mean cost
  (USD / tokens), mean wall-clock
- Cost-adjusted efficiency axis prevents "win by burning $500 per task"
- Telemetry fidelity flag per solver (`full` vs `external`)

**Saboteur leaderboard** (dual, GAN-style)
- Rating per generation; stump-rate by bug class; referee rejection rate
- Reveals which sabotage strategies are hardest - publishable insight on its
  own, and keeps the arms race legible

## Layer 5: Self-modification economy (scoring's output signal)

- Solver fixes the bug: Saboteur loses and earns **200 characters** of
  self-modification budget (base rate).
- Refinement: payout scales with margin of defeat - a Solver that won fast and
  cheap yields a larger budget credit than a narrow, expensive win. The
  Saboteur's learning signal is proportional to how badly it was beaten.
- Full mechanics in [08-self-modification.md](08-self-modification.md).

## Reporting

Per batch: JSON results + markdown leaderboard artifacts, rating deltas,
significance annotations, and canned telemetry analyses
(see [09-observability.md](09-observability.md)). Instance hashes published at
batch time; instance contents only after the eval window closes.

## Publication (`src/puppy_bench/publish/`, issue #26)

- **Static site** (`publish/site.py`): renders every batch's leaderboard JSON
  into dependency-free HTML (`puppy-bench publish-site`). Host it anywhere
  static files go - no server, no framework.
- **Post-window disclosure** (`publish/disclosure.py`): each batch's eval
  window is registered (`puppy-bench close-window <batch> <iso>`); once it
  closes, `puppy-bench disclose` verifies every private provenance record
  against the hash published at batch time (tamper evidence) and emits a
  public `disclosure.json` beside the leaderboard. The site shows hashes
  only while a window is open, full provenance after disclosure.
