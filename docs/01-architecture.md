# Architecture

## Tech stack

| Concern | Choice | Rationale |
|---|---|---|
| Language | Python 3.12+ | Ecosystem fit; matches SWE-bench conventions |
| Packaging | `uv` + `pyproject.toml` | Fast, lockfile-driven |
| Agent runtime | **code-puppy as SDK** | 100+ providers / thousands of models via pydantic-ai; headless `-p` execution; JSON-defined agents; `agent_manager` API |
| Sandboxing | Docker (one container per task instance) | Reproducibility + isolation from untrusted repo code |
| Observability | **Logfire** (pydantic-ai native instrumentation) | Free, deep telemetry; SQL-queryable spans; see [09-observability.md](09-observability.md) |
| Ratings | `trueskill` | Uncertainty-aware skill ratings over matches |
| GitHub access | GraphQL via `httpx` | Efficient PR/issue mining within rate limits |

## Components

```
┌─────────────────────────────────────────────────────────────┐
│                     puppy-bench harness                     │
│                                                             │
│  ┌──────────┐   ┌───────────┐   ┌──────────────────┐        │
│  │  Miner   │──►│ Snapshot  │──►│  Sandbox (Docker) │       │
│  │ (GitHub) │   │  Builder  │   │  per-instance     │       │
│  └──────────┘   └───────────┘   └───────┬──────────┘        │
│                                          │                  │
│              ┌───────────────────────────┼──────────┐       │
│              ▼                           ▼          ▼       │
│        ┌──────────┐               ┌──────────┐ ┌─────────┐  │
│        │ Saboteur │──manifest────►│ Referee  │ │ Solver  │  │
│        │ (code-   │               │ (gate +  │ │ adapter │  │
│        │  puppy   │               │  oracle  │ │ (any CLI│  │
│        │  agent)  │               │  tests)  │ │ harness)│  │
│        └────┬─────┘               └────┬─────┘ └────┬────┘  │
│             │                          │            │       │
│             │                          ▼            │       │
│             │                    ┌──────────┐       │       │
│             │◄──budget credit────│ Scoring  │◄──────┘       │
│             │                    │ + Elo    │               │
│             ▼                    └────┬─────┘               │
│        ┌──────────┐                   ▼                     │
│        │ Evolution│             ┌───────────┐               │
│        │ (lineage │             │Leaderboard│               │
│        │ + ledger)│             └───────────┘               │
│        └──────────┘                                         │
│                                                             │
│  All in-process agents instrumented via Logfire ────────► │
└─────────────────────────────────────────────────────────────┘
```

### Miner (`src/puppy_bench/sourcing/miner.py`)
Samples merged PR + linked-issue pairs from popular repos within the recency
window. Filters: passing CI, non-trivial diff, linked issue, language allowlist.

### Snapshot Builder (`src/puppy_bench/sourcing/snapshot.py`)
Clones at the PR's **merge-base** (the commit the author started from), deletes
`.git`, runs a fresh `git init`, and applies the PR diff as uncommitted changes.
Records a private provenance hash (repo, PR number, base SHA) that is never
exposed to the Solver.

### Sandbox (`src/puppy_bench/sandbox/`)
Per-instance Docker containers. Environment detection, dependency install, test
command discovery, cached image layers. See [03-sandbox.md](03-sandbox.md).

### Saboteur (`agents/saboteur.json` + `src/puppy_bench/saboteur/driver.py`)
A code-puppy JSON agent invoked headless inside the sandbox. Outputs a sabotaged
diff plus a secret `SabotageManifest`. See [04-saboteur.md](04-saboteur.md).

### Referee (`src/puppy_bench/referee/`)
Neutral component. Validates sabotage fairness and generates hidden oracle tests
from the clean-vs-sabotaged behavioral diff. See [05-referee.md](05-referee.md).

### Solver adapter (`src/puppy_bench/solver/adapter.py`)
Generic protocol for launching any CLI harness (code-puppy headless, claude-code,
aider, ...) against the sandbox. See [06-solver-harness.md](06-solver-harness.md).

### Scoring & ratings (`src/puppy_bench/scoring/`)
Weighted component scoring, referee-gated validity, TrueSkill ratings for both
Solvers and Saboteur generations, dual leaderboards.
See [07-scoring-and-ratings.md](07-scoring-and-ratings.md).

### Evolution (`src/puppy_bench/evolution/`)
Self-modification budget ledger and the Saboteur lineage git repo.
See [08-self-modification.md](08-self-modification.md).

## Core domain models (`src/puppy_bench/models.py`)

All pydantic models:

- `TaskInstance` — repo, PR/issue refs, base SHA, sandbox image, test command,
  provenance hash
- `SabotageManifest` — per-bug records: file, hunk, bug class, rationale,
  expected failure mode. **Secret**: never enters the Solver's context
- `MatchResult` — solver id, saboteur generation, component scores, referee
  verdict, telemetry refs, cost/latency
- `SaboteurGeneration` — lineage commit SHA, budget spent, parent generation,
  rating
- `Ledger` — append-only budget credit/debit records

## Key invariants

1. The Solver never sees: the sabotage manifest, oracle tests, provenance hash,
   or the original clean PR diff.
2. The Saboteur never touches: the Referee, scoring code, ledger, or ratings
   (immutable-path enforcement lives *outside* the Saboteur's process).
3. Every match is reproducible from `(instance, saboteur generation, seed)`.
4. All in-process agent activity flows through Logfire spans under a `match`
   parent span.
