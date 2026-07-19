# Solver Harness Adapter

## Role

The Solver is the model/harness under evaluation. puppy-bench evaluates
*harnesses*, not bare models: any CLI coding agent can be plugged in
(code-puppy headless, claude-code, aider, custom harnesses), each optionally
paired with any model its harness supports.

## What the Solver receives

Inside a fresh, network-isolated sandbox container:

- The sabotaged workspace (base tree committed; sabotaged PR changes present as
  uncommitted modifications)
- The linked issue text and PR description (task framing: "this work-in-progress
  change set is intended to resolve this issue; it is believed to contain
  defects - find and fix them")
- Nothing else. No manifest, no oracle tests, no provenance, no clean diff.

## What the Solver must produce

- A repaired workspace (its edits, applied in place)
- Optionally, a structured defect report (`REPORT.json` convention): claimed
  bug locations and descriptions. This feeds the **detection** score component
  with file/hunk overlap against the manifest. Harnesses that cannot emit a
  report simply forgo detection credit granularity (fix-only scoring still
  applies).

## Adapter protocol (`src/puppy_bench/solver/adapter.py`)

Solver configs are declarative TOML (`configs/solvers/*.toml`):

```toml
[solver]
id = "code-puppy-gpt-x"
kind = "cli"
command = ["code-puppy", "-p", "{prompt_file}", "--model", "gpt-x"]
workdir = "{workspace}"
timeout_seconds = 3600
telemetry_fidelity = "full"   # "full" (in-process pydantic-ai) | "external"

[solver.env]
# provider keys injected at launch, never baked into images
```

The adapter:
1. Prepares the container and prompt file.
2. Launches the harness with resource limits and wall-clock timeout.
3. Captures exit status, stdout/stderr, workspace diff stats.
4. Collects telemetry (see below), then hands the final tree to scoring.

## Telemetry fidelity

| Fidelity | Applies to | What we get |
|---|---|---|
| `full` | In-process pydantic-ai harnesses (code-puppy as SDK) | Complete Logfire spans: every model request, tool call, token usage incl. Anthropic cache read/write tokens |
| `external` | Out-of-process CLIs (claude-code, aider, ...) | Wrapper span only: wall-clock, exit status, diff stats, plus self-reported cost/token JSON if the harness offers it |

Leaderboards display telemetry fidelity per solver so cost/efficiency
comparisons are honest. See [09-observability.md](09-observability.md).

## Fairness rules

- Every Solver in an eval batch faces the identical sabotaged instances (same
  seed), enabling paired statistical comparison.
- Same container image, same resource limits, same timeout per instance.
- Network isolation is uniform (no retrieval advantage).
- Anchor solvers (frozen reference harness+model configs) run in every batch
  for rating calibration.
