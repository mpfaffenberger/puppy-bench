# Sandbox Runtime

## Requirements

- One Docker container per task instance; no state shared between instances.
- Untrusted code (arbitrary OSS repos + LLM-written patches) never executes on
  the host.
- Network-isolated during the solve phase (leakage + safety).
- Reproducible: same instance + same image digest = same environment.

## Environment construction (`src/puppy_bench/sandbox/docker_env.py`)

Ecosystem-specific policy lives in the `sandbox/ecosystems.py` registry
(issue #24); `docker_env.py` only assembles Dockerfiles and containers.
Detection is **Python-first** for polyglot repos, then Node/TS, Go, Rust:

| Ecosystem | Package manager detection | Runtime version | Base image |
|---|---|---|---|
| Python | `uv.lock` > `poetry.lock` > `Pipfile.lock` > `requirements*.txt` > bare `pyproject.toml` | `requires-python` > `.python-version` > CI | `python:X.Y-slim` |
| Node/TS | `package-lock.json` > `yarn.lock` > `pnpm-lock.yaml` > bare `package.json` | `.nvmrc` > `engines.node` > CI | `node:X-slim` |
| Go | `go.mod` (+`go.sum` for cache key) | `go` directive > CI | `golang:X.Y` |
| Rust | `Cargo.toml` (+`Cargo.lock` for cache key) | `rust-toolchain(.toml)` | `rust:X.Y-slim` |

Build steps are shared: install deps per ecosystem, snapshot as a cached
layer keyed on lockfile hash + language + runtime version, copy the
workspace in, non-root `bench` user. Adding an ecosystem is one new
`Ecosystem` subclass - no orchestrator changes.

Known-hard problem: arbitrary-repo env setup is the single largest effort sink
in SWE-bench-style systems. Mitigations: curated repo allowlist, cached images,
fail-fast with instance rejection (a rejected instance is simply resampled).

## Test running (`src/puppy_bench/sandbox/test_runner.py`)

1. Discover test command: CI workflow parsing (`.github/workflows`) using the
   ecosystem's test-line pattern, then per-language convention fallbacks
   (`pytest`, `npm test`/`vitest`, `go test ./...`, `cargo test`).
2. **Flakiness quarantine**: at snapshot time, run the suite 2-3x on the clean
   tree. Tests that do not pass deterministically are quarantined and excluded
   from all gating and scoring for that instance.
3. Structured results: JUnit XML parsed into per-test pass/fail records, used
   by both the Referee gate and scoring. JUnit emitters per ecosystem:
   pytest `--junitxml`, vitest's native junit reporter, `gotestsum` for Go.
   Ecosystems without one (e.g. cargo) get a synthesized suite-level record
   from the exit code, so downstream logic stays uniform.

## Container roles

| Phase | Container | Network | Notes |
|---|---|---|---|
| Snapshot verification | ephemeral | on (deps install) | flake quarantine happens here |
| Sabotage | Saboteur's container | off | Saboteur edits the workspace; self-mod also executes only in-container |
| Referee gate | fresh container | off | clean and sabotaged trees compared |
| Solve | fresh container | off | Solver harness runs here |
| Scoring | fresh container | off | oracle + upstream tests on the Solver's final tree |

Fresh containers per phase prevent cross-phase contamination (e.g. the Saboteur
leaving hints or traps in the filesystem outside the workspace, or the Solver
finding Referee artifacts).

## Resource limits

Per-container CPU/memory caps and wall-clock timeouts (configurable per phase).
Timeouts are recorded in telemetry and count as failures for the timed-out party.
