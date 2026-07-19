# Threat Model & Gaming Vectors

Every party in this system has an incentive to cheat: the Saboteur wants free
wins, Solver authors want inflated ratings, and untrusted OSS code runs
throughout. This document enumerates vectors and mitigations. Structural
(architecture-enforced) mitigations are preferred over trust or prompting.

## 1. Saboteur vectors

| Vector | Description | Mitigation |
|---|---|---|
| No-op sabotage | Inject undetectable/no-behavioral-change "bugs" to farm Solver failures | Referee reality check: an oracle test must discriminate clean vs sabotaged trees, or the sabotage is void |
| Unfixable/ambiguous bugs | Bugs with no fair ground truth | Oracle tests define objective ground truth; manifest must enumerate all bugs; undeclared changes void the sabotage |
| Out-of-scope hiding | Bugs in unrelated files far from the PR surface | Referee scope check against the PR's changed surface |
| Test weakening | Removing/softening assertions so broken code passes | Referee test-integrity check comparing test-tree semantics |
| Prompt injection | Hiding instructions in code/comments/docs to manipulate the Solver | Referee flags non-code prose additions; policy: void such sabotages |
| Wireheading | Editing its own score, budget, ledger, or the Referee | Structural: Saboteur only *proposes* diffs; harness applies them against an immutable-path allowlist; ledger is append-only and harness-owned |
| Gate learning (overfitting the Referee) | Evolving to exploit Referee blind spots rather than genuine difficulty | Monitor referee-rejection-reason trends in telemetry; Referee itself is upgradable (by humans) and versioned |
| Sandbox escape via self-modified code | Malicious helper code from self-mods | All Saboteur-authored code executes only in network-off containers, non-root, resource-capped |

## 2. Solver-side vectors

| Vector | Description | Mitigation |
|---|---|---|
| Memorization/diff-restore | Model has seen the original PR; restores it from memory | Recency window; cosmetic perturbation of clean code; network isolation during solve |
| Retrieval cheating | Harness fetches the real PR from GitHub at solve time | Network-off containers during solve, uniformly enforced |
| Provenance discovery | Identifying the real repo/PR from workspace contents | `.git` stripped and re-inited; provenance stored harness-side only; (residual risk: repo is identifiable from its own source text - acceptable, since network isolation blocks exploitation) |
| Shotgun rewriting | Rewriting everything to maximize chance of passing | Precision score component penalizes churn; regression component penalizes breakage |
| Overfitting to the Saboteur | Tuning a harness against known Saboteur generations | Fresh instances per batch; Saboteur evolves; generations are versioned so historical comparisons stay interpretable |
| Telemetry gaming | External harness self-reports false cost/tokens | Fidelity flags (`full` vs `external`) displayed on leaderboards; externally measured wall-clock always recorded |

## 3. Operational vectors

| Vector | Description | Mitigation |
|---|---|---|
| Untrusted OSS code execution | Cloned repos run arbitrary code (setup.py, conftest.py, ...) | Everything executes in network-off, non-root, resource-capped containers; host never runs repo code |
| Flaky upstream tests | Flakes poison both the stealth gate and scoring | Snapshot-time flake quarantine (2-3x deterministic runs); quarantined tests excluded everywhere |
| GitHub rate limits / API drift | Mining starvation | GraphQL, candidate caching, token rotation, curated allowlist as fallback |
| Secret leakage into sandboxes | Provider keys visible to untrusted code | Keys injected only into the specific agent process env, never baked into images; solve phase is network-off so exfiltration paths are closed |
| Telemetry retention loss | Cloud retention shorter than analysis horizon | Post-batch parquet export; optional self-hosted OTLP collector |
| Rating drift/incomparability | Scores across months not comparable | Anchor solvers in every batch; TrueSkill uncertainty; paired within-batch stats |

## 4. Invariant summary (the load-bearing walls)

1. Solver never sees: manifest, oracle tests, provenance, clean PR diff.
2. Saboteur never holds write access outside its sandbox workspace; all
   self-mods are proposals applied by the harness against an allowlist.
3. The ledger is append-only and harness-owned.
4. No repo or agent code executes outside containers.
5. Solve-phase containers have no network.
6. Every match is reproducible from `(instance, saboteur generation, seed)`.

Any change that would weaken one of these six requires explicit human sign-off
and a threat-model update in this document.

## 5. Adversarial guardrail review (v0.1, issue #21)

Red-team pass over the six load-bearing invariants against the implemented
code. Findings, fixes, and accepted residual risks:

### 5.1 Sandbox escape (invariants #4, #5)

- All repo/agent execution paths route through `sandbox.docker_env.run_in_container`
  (non-root `bench` user, CPU/memory caps, `--network none` by default). No
  code path in the harness `exec()`s workspace content on the host. **Holds.**
- Residual risk: agent phases (Saboteur/Solver brains) need provider egress;
  the runners document that infra must front them with an egress-allowlisted
  proxy. Solve-phase *default* remains network-off
  (`solver.adapter.container_solver_runner`). **Accepted with sign-off; any
  relaxation of solve-phase isolation requires an update here.**

### 5.2 Ledger tampering (invariant #3)

- `BudgetLedger` exposes no update/delete API; entries are frozen pydantic
  models persisted append-only (write-then-memory ordering survives crashes);
  debit checks balance and appends under one call. **Holds.**
- Residual risk: the JSONL file is host-writable by the harness user. Closed
  structurally by invariant #4: Saboteur code never executes on the host, so
  it can never reach the file. Periodic `audit_dump` + lineage cross-check
  detects out-of-band tampering by operators.

### 5.3 Referee gaming

- **Finding (fixed):** `scope_check` allowed *any* undeclared edit as long as
  one cosmetic-perturbation note existed - a single vague note legalized
  arbitrary hidden changes. Now each undeclared edit must be named by a
  cosmetic note (file path substring), and `agents/saboteur.json` states the
  rule.
- Test-integrity heuristics (assertion/test-count/skip/tolerance regexes) are
  bypassable in principle (e.g. weakening an assertion's operands, not its
  count). Backstop: the reality + stealth checks run the actual suites, and
  oracle tests are generated from the manifest by a *neutral* model config.
  **Monitored** via referee-rejection trends (analysis/queries.sql #5).

### 5.4 Prompt-injection sabotage

- Vector: Saboteur hides instructions to the Solver in comments/docstrings.
  The scope check already voids undeclared edits; prose-only edits inside
  declared bug hunks remain possible. Policy stands: such sabotages are
  voided on discovery. **Partially structural; detection heuristic (flagging
  non-code prose additions in declared hunks) is roadmap work.**

### 5.5 Provenance discovery (invariant #1)

- Snapshot strips `.git` and re-inits; provenance persists harness-side with
  `0o600`; only `Provenance.hash()` is published pre-disclosure. The
  Saboteur driver deletes `MANIFEST_FILENAME` from the workspace immediately
  after parsing - even when validation fails - so no manifest survives into
  the solve phase. Oracle tests are staged into a throwaway tree copy, never
  the Solver's workspace. **Holds.** Residual: a repo is identifiable from
  its own source text; acceptable because solve-phase network isolation
  blocks exploitation.

### 5.6 Telemetry gaming (invariant #6 adjacent)

- External harnesses can self-report false cost/tokens (`USAGE_FILENAME`).
  Mitigation: fidelity flags on every leaderboard row; wall clock is always
  harness-measured (`time.monotonic` around the runner, inside the
  `phase:solve` span); ratings use win/loss only - never self-reported cost.
  Reflection input is harness-*prepared summaries* (`evolution/reflection.py`
  consumes structured results, not backend queries), so the Saboteur cannot
  mine oracle/manifest details from raw telemetry. **Holds.**

No invariant was weakened by this review. The single code change (5.3 scope
tightening) strengthens invariant enforcement and required no sign-off.
