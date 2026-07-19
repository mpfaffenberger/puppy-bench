# Build Roadmap

Estimates assume one primary implementer plus agent assistance. Phases are
sequential unless noted; tasks within a phase can often parallelize.

## Phase 1: Foundation (~0.5 day)

- [x] 1.1 Scaffold package: `pyproject.toml` (uv), `src/puppy_bench/`, local
      path dependency on code-puppy, ruff + pytest config
- [x] 1.2 Core pydantic domain models: `TaskInstance`, `SabotageManifest`,
      `MatchResult`, `SaboteurGeneration`, `Ledger`
      (`src/puppy_bench/models.py`)

## Phase 2: Task Sourcing (~1 day)

- [x] 2.1 GitHub miner: GraphQL sampling of merged PR+issue pairs, 30-60 day
      window, filters (CI green, linked issue, diff size, language allowlist),
      candidate cache (`src/puppy_bench/sourcing/miner.py`)
- [x] 2.2 Snapshot builder: clone at merge-base, strip `.git`, fresh init,
      apply PR diff uncommitted, private provenance hash
      (`src/puppy_bench/sourcing/snapshot.py`)

## Phase 3: Sandbox Runtime (~1-1.5 days)

- [x] 3.1 Docker per-instance envs: Python-only detection (uv/poetry/pip),
      cached image builds, non-root user, resource limits
      (`src/puppy_bench/sandbox/docker_env.py`)
- [x] 3.2 Test runner: CI-workflow-derived test command discovery, JUnit
      parsing, flakiness quarantine (2-3x runs at snapshot time)
      (`src/puppy_bench/sandbox/test_runner.py`)

Note: this phase is the historical effort sink of SWE-bench-style systems.
Scope aggressively; a rejected instance is just resampled.

## Phase 4: Saboteur + Referee (~1.5 days)

- [x] 4.1 Saboteur as code-puppy JSON agent, headless in-sandbox invocation,
      manifest emission, retry loop
      (`agents/saboteur.json`, `src/puppy_bench/saboteur/driver.py`)
- [x] 4.2 Referee gate: stealth / reality / scope / test-integrity checks;
      oracle test generation (manifest-guided, differential, PR-derived)
      (`src/puppy_bench/referee/gate.py`, `oracle_gen.py`)

## Phase 5: Solver Adapter (~0.5 day)

- [x] 5.1 Generic CLI harness protocol, TOML solver configs, prompt assembly,
      launch + capture, REPORT.json convention
      (`src/puppy_bench/solver/adapter.py`, `configs/solvers/`)

## Phase 6: Observability & Scoring (~1 day)

- [x] 6.0 Logfire bootstrap: `configure()` + `instrument_pydantic_ai()`,
      OTLP/self-host option (`src/puppy_bench/telemetry.py`)
- [x] 6.1 Benchmark-semantic spans woven through all phases (batch / match /
      phase hierarchy with domain attributes)
- [x] 6.2 External-solver telemetry shim + fidelity flags
- [x] 6.3 Component scoring implementation (weights in `configs/scoring.toml`)
      (`src/puppy_bench/scoring/score.py`)
- [x] 6.4 TrueSkill ratings, anchor calibration, dual leaderboards, JSON +
      markdown reports (`src/puppy_bench/scoring/ratings.py`,
      `leaderboard.py`)
- [x] 6.5 Canned analysis SQL (`analysis/queries.sql`); parquet batch export
      for long-horizon retention

## Phase 7: Self-Modification Loop (~1 day)

- [x] 7.1 Append-only budget ledger (200 chars base, margin-scaled), lineage
      git repo, generation tagging
      (`src/puppy_bench/evolution/ledger.py`, `lineage.py`)
- [x] 7.2 Guardrails: diff-proposal flow, immutable-path allowlist, in-sandbox
      execution of Saboteur code, char-budget enforcement at apply time, audit
      log, human-review valve, rollback
- [x] 7.3 Self-reflection pass: harness-prepared telemetry summaries fed to
      the Saboteur before self-mod proposal

## Phase 8: Integration & QA (~1 day)

- [x] 8.1 End-to-end smoke test on 2-3 small real repos: mine -> snapshot ->
      sabotage -> gate -> solve -> score -> rate -> credit -> reflect
- [x] 8.2 Unit tests: miner filters, snapshot correctness, scoring math,
      ledger invariants
- [x] 8.3 Adversarial guardrail review: sandbox escape, ledger tampering,
      referee gaming; written threat-model pass
      (update [11-threat-model.md](11-threat-model.md))

## Later / stretch

- [x] Item Response Theory (2PL) scoring layer (#22:
      `src/puppy_bench/scoring/irt.py`)
- [x] Saboteur population pool (tournament selection) instead of single
      lineage (#23: `src/puppy_bench/evolution/population.py`)
- [x] Bug-class diversity pressure in the sabotage economy (#25:
      `src/puppy_bench/evolution/diversity.py`)
- [ ] **Deferred** (#24): additional language ecosystems beyond Python.
      v1 sandbox env detection is deliberately Python-only (uv/poetry/
      pipenv/pip/bare) - the effort-sink note above applies doubly to
      polyglot CI reconstruction. The seams are ready: `EnvSpec`,
      `discover_test_command`, and JUnit parsing are language-agnostic
      interfaces; adding an ecosystem means a new detector + Dockerfile
      template, no orchestrator changes.
- [ ] **Deferred** (#26): public leaderboard site + post-window instance
      disclosure automation. Blocked on running real batches first;
      `scoring/leaderboard.py` already emits the JSON + markdown artifacts
      a static site would consume, and provenance stays hash-only until a
      window closes (docs/02), so disclosure is a publishing task, not an
      engine change.
