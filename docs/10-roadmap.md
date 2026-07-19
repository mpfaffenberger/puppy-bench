# Build Roadmap

Estimates assume one primary implementer plus agent assistance. Phases are
sequential unless noted; tasks within a phase can often parallelize.

## Phase 1: Foundation (~0.5 day)

- [ ] 1.1 Scaffold package: `pyproject.toml` (uv), `src/puppy_bench/`, local
      path dependency on code-puppy, ruff + pytest config
- [ ] 1.2 Core pydantic domain models: `TaskInstance`, `SabotageManifest`,
      `MatchResult`, `SaboteurGeneration`, `Ledger`
      (`src/puppy_bench/models.py`)

## Phase 2: Task Sourcing (~1 day)

- [ ] 2.1 GitHub miner: GraphQL sampling of merged PR+issue pairs, 30-60 day
      window, filters (CI green, linked issue, diff size, language allowlist),
      candidate cache (`src/puppy_bench/sourcing/miner.py`)
- [ ] 2.2 Snapshot builder: clone at merge-base, strip `.git`, fresh init,
      apply PR diff uncommitted, private provenance hash
      (`src/puppy_bench/sourcing/snapshot.py`)

## Phase 3: Sandbox Runtime (~1-1.5 days)

- [ ] 3.1 Docker per-instance envs: Python-only detection (uv/poetry/pip),
      cached image builds, non-root user, resource limits
      (`src/puppy_bench/sandbox/docker_env.py`)
- [ ] 3.2 Test runner: CI-workflow-derived test command discovery, JUnit
      parsing, flakiness quarantine (2-3x runs at snapshot time)
      (`src/puppy_bench/sandbox/test_runner.py`)

Note: this phase is the historical effort sink of SWE-bench-style systems.
Scope aggressively; a rejected instance is just resampled.

## Phase 4: Saboteur + Referee (~1.5 days)

- [ ] 4.1 Saboteur as code-puppy JSON agent, headless in-sandbox invocation,
      manifest emission, retry loop
      (`agents/saboteur.json`, `src/puppy_bench/saboteur/driver.py`)
- [ ] 4.2 Referee gate: stealth / reality / scope / test-integrity checks;
      oracle test generation (manifest-guided, differential, PR-derived)
      (`src/puppy_bench/referee/gate.py`, `oracle_gen.py`)

## Phase 5: Solver Adapter (~0.5 day)

- [ ] 5.1 Generic CLI harness protocol, TOML solver configs, prompt assembly,
      launch + capture, REPORT.json convention
      (`src/puppy_bench/solver/adapter.py`, `configs/solvers/`)

## Phase 6: Observability & Scoring (~1 day)

- [ ] 6.0 Logfire bootstrap: `configure()` + `instrument_pydantic_ai()`,
      OTLP/self-host option (`src/puppy_bench/telemetry.py`)
- [ ] 6.1 Benchmark-semantic spans woven through all phases (batch / match /
      phase hierarchy with domain attributes)
- [ ] 6.2 External-solver telemetry shim + fidelity flags
- [ ] 6.3 Component scoring implementation (weights in `configs/scoring.toml`)
      (`src/puppy_bench/scoring/score.py`)
- [ ] 6.4 TrueSkill ratings, anchor calibration, dual leaderboards, JSON +
      markdown reports (`src/puppy_bench/scoring/ratings.py`,
      `leaderboard.py`)
- [ ] 6.5 Canned analysis SQL (`analysis/queries.sql`); parquet batch export
      for long-horizon retention

## Phase 7: Self-Modification Loop (~1 day)

- [ ] 7.1 Append-only budget ledger (200 chars base, margin-scaled), lineage
      git repo, generation tagging
      (`src/puppy_bench/evolution/ledger.py`, `lineage.py`)
- [ ] 7.2 Guardrails: diff-proposal flow, immutable-path allowlist, in-sandbox
      execution of Saboteur code, char-budget enforcement at apply time, audit
      log, human-review valve, rollback
- [ ] 7.3 Self-reflection pass: harness-prepared telemetry summaries fed to
      the Saboteur before self-mod proposal

## Phase 8: Integration & QA (~1 day)

- [ ] 8.1 End-to-end smoke test on 2-3 small real repos: mine -> snapshot ->
      sabotage -> gate -> solve -> score -> rate -> credit -> reflect
- [ ] 8.2 Unit tests: miner filters, snapshot correctness, scoring math,
      ledger invariants
- [ ] 8.3 Adversarial guardrail review: sandbox escape, ledger tampering,
      referee gaming; written threat-model pass
      (update [11-threat-model.md](11-threat-model.md))

## Later / stretch

- Item Response Theory (2PL) scoring layer
- Saboteur population pool (tournament selection) instead of single lineage
- Additional language ecosystems beyond Python
- Bug-class diversity pressure in the sabotage economy
- Public leaderboard site; post-window instance disclosure automation
