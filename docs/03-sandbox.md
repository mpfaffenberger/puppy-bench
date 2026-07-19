# Sandbox Runtime

## Requirements

- One Docker container per task instance; no state shared between instances.
- Untrusted code (arbitrary OSS repos + LLM-written patches) never executes on
  the host.
- Network-isolated during the solve phase (leakage + safety).
- Reproducible: same instance + same image digest = same environment.

## Environment construction (`src/puppy_bench/sandbox/docker_env.py`)

Launch scope is **Python-only** to keep environment detection tractable:

1. Detect package manager: `uv.lock` > `poetry.lock` > `Pipfile.lock` >
   `requirements*.txt` > `pyproject.toml` bare.
2. Detect Python version from `pyproject.toml` / `.python-version` / CI config.
3. Build image: base `python:X.Y-slim`, install deps, snapshot as a cached
   layer keyed on lockfile hash.
4. Copy the snapshot workspace in; the container gets a non-root user.

Known-hard problem: arbitrary-repo env setup is the single largest effort sink
in SWE-bench-style systems. Mitigations: curated repo allowlist, cached images,
fail-fast with instance rejection (a rejected instance is simply resampled).

## Test running (`src/puppy_bench/sandbox/test_runner.py`)

1. Discover test command: CI workflow parsing (`.github/workflows`), then
   convention fallbacks (`pytest`, `python -m pytest`, tox/nox envs).
2. **Flakiness quarantine**: at snapshot time, run the suite 2-3x on the clean
   tree. Tests that do not pass deterministically are quarantined and excluded
   from all gating and scoring for that instance.
3. Structured results: JUnit XML parsed into per-test pass/fail records, used
   by both the Referee gate and scoring.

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
