# Observability: Logfire

## Why Logfire

puppy-bench lives in code-puppy land, and code-puppy is pydantic-ai under the
hood. code-puppy already ships `logfire-api` (the zero-overhead shim) with
`ignore_no_config = true` - the instrumentation call-sites are already baked in
and dormant. The moment puppy-bench installs real `logfire` and configures it,
every agent run lights up with full OpenTelemetry traces:

- Every model request/response span
- Every tool call with arguments and results
- Retries, errors, latencies
- **Per-request token usage, including Anthropic's
  `cache_creation_input_tokens` / `cache_read_input_tokens`** - pydantic-ai's
  usage tracking records whatever the provider reports, provider-agnostically
  (fields are simply absent for providers that do not report them)

And the relational-analysis story comes free: **Logfire is SQL-queryable**
(DataFusion/Postgres dialect). "Go back, analyze tool calls, count tokens"
is literal SQL over spans - no bespoke schema to build or maintain.

## Bootstrap (`src/puppy_bench/telemetry.py`)

```python
import logfire

logfire.configure(
    service_name="puppy-bench",
    environment=settings.environment,   # "dev" | "batch-<id>"
)
logfire.instrument_pydantic_ai()
```

Saboteur, Referee (LLM-backed steps), and the code-puppy reference Solver all
run in-process, so they instrument for free.

Export targets: Logfire cloud (`LOGFIRE_TOKEN`) or any OTLP endpoint for
self-hosted retention.

## Benchmark-semantic span hierarchy

Custom parent spans give every LLM/tool span queryable context:

```
[batch]      batch_id, seed, window, solver_ids, saboteur_generation
  [match]    match_id, instance_id, repo_hash, solver_id, saboteur_generation
    [phase:sabotage]      attempts, manifest_bug_classes, retry_reasons
    [phase:referee_gate]  verdict, rejection_reason, oracle_test_count
    [phase:solve]         telemetry_fidelity, wall_clock, exit_status, diff_stats
    [phase:score]         component scores, outcome, rating_delta, budget_credit
```

All domain attributes are set on these spans; pydantic-ai's auto-spans nest
underneath them.

## External-solver telemetry shim

Out-of-process Solvers (claude-code, aider, ...) do not emit pydantic-ai spans.
The adapter wraps them in the `phase:solve` span capturing what is externally
observable: wall-clock, exit status, workspace diff stats, and self-reported
cost/token JSON where the harness provides it. Leaderboards flag telemetry
fidelity per solver (`full` vs `external`) so efficiency comparisons stay
honest.

## Canned analyses (`analysis/queries.sql`)

The questions we will actually ask, as ready-made SQL:

- Token spend and cache-write/read economics per match, per phase, per provider
- Tool-call count and sequence distributions per phase and per solver
- Cost per resolved instance; cost vs rating scatter
- Saboteur-generation effectiveness curves (stump rate over generations)
- Referee rejection reasons over time (is the Saboteur learning the gate?)

## Telemetry as Saboteur learning signal

The self-reflection step ([08-self-modification.md](08-self-modification.md))
queries the Saboteur's own match telemetry: which sabotages died at the gate
and why, which bug classes got fixed fastest, what winning Solvers' tool
sequences looked like. Much richer than win/loss, zero extra plumbing.

Boundary: the Saboteur receives *summaries derived from* telemetry, prepared by
the harness - it never gets raw query access to the telemetry backend (which
contains oracle-test and manifest details for other matches, plus scoring
internals).

## Retention

Logfire cloud-tier retention may be shorter than the analysis horizon. If
batches must be comparable months apart: export batch span data to parquet
after each run (small task in the roadmap), or point the OTLP exporter at a
self-hosted collector.
