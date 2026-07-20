# Observability: Logfire

## Why Logfire

Logfire gives us OpenTelemetry traces plus SQL-queryable storage. Native
pydantic-ai harnesses still light up automatically, but benchmark telemetry no
longer depends on a particular SDK: an OpenAI/Anthropic-compatible proxy records
model traffic from arbitrary endpoint-configurable harnesses.

- Every proxied model request/response (including SSE streams)
- Solver vs Saboteur role, protocol, model, path, latency, and status
- Provider usage payloads, including Anthropic cache creation/read tokens
- Native tool-call/retry spans where a harness also emits OpenTelemetry
- Harness-external wall clock, process status, and workspace diff statistics

The proxy records payloads but strips credentials and cookies from logged
headers. Provider-reported usage is retained without forcing it into one lossy
schema; fields absent from a provider remain absent.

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

Native pydantic-ai calls instrument for free. External harnesses route through
the proxy described below. Export targets are Logfire cloud (`LOGFIRE_TOKEN`)
or any OTLP endpoint for self-hosted retention.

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

## Harness-neutral LLM proxy

Run `puppy-bench proxy` as a sidecar on the same OCI network as agent
containers. It forwards bytes without translating schemas:

```text
/solver/openai/<upstream-path>       -> OpenAI-compatible upstream
/solver/anthropic/<upstream-path>    -> Anthropic-compatible upstream
/saboteur/openai/<upstream-path>     -> OpenAI-compatible upstream
/saboteur/anthropic/<upstream-path>  -> Anthropic-compatible upstream
```

Configure shared defaults with `PUPPY_BENCH_PROXY_OPENAI_UPSTREAM` and
`PUPPY_BENCH_PROXY_ANTHROPIC_UPSTREAM` (official APIs are defaults). Override
individual role/protocol routes when competitors use different backends:

```text
PUPPY_BENCH_PROXY_SOLVER_OPENAI_UPSTREAM
PUPPY_BENCH_PROXY_SOLVER_ANTHROPIC_UPSTREAM
PUPPY_BENCH_PROXY_SABOTEUR_OPENAI_UPSTREAM
PUPPY_BENCH_PROXY_SABOTEUR_ANTHROPIC_UPSTREAM
```

Set `PUPPY_BENCH_LLM_PROXY_URL` on the orchestrator; container runners inject the
standard OpenAI/Anthropic base-URL variables with the correct role prefix.
Separate paths provide role attribution without operating two redundant proxy
processes. Deploying two instances is still possible when network policy or
credentials require harder isolation.

### Seedable model registry

Set `PUPPY_BENCH_PROXY_MODELS_FILE` to a mounted Code Puppy-format JSON object.
The proxy accepts `custom_openai`, `custom_openai_responses`, and
`custom_anthropic` entries. Each registry key becomes a public model ID at
`GET /v1/models`; its `name` is sent upstream, and `custom_endpoint.url`,
`api_key`, and `headers` control routing. `$ENV_VAR` values resolve in the proxy
process, keeping real provider credentials out of agent containers. Registered
models override role-level upstream defaults; unregistered models retain
transparent fallback routing. Protocol-specific lists are also available at
`/<role>/<protocol>/v1/models`.

OAuth model types are intentionally skipped: their token refresh and proprietary
endpoint behavior require an explicit adapter, not merely a JSON URL rewrite.

This works with **any CLI harness whose provider endpoint is configurable**.
The command, prompt convention, report convention, model provider, and agent
SDK remain independent concerns. Hard-coded TLS destinations require a custom
adapter; transparent MITM is intentionally not the default.

### Code Puppy adapter

For Code Puppy, generate a minimal role-local home using
`code_puppy_models.write_role_config()`. It writes only `extra_models.json` and
`puppy.cfg`; mount that directory at `/root/.code_puppy` instead of exposing a
real user profile containing OAuth tokens, history, and plugins. The generated
models are named `puppy-bench-solver` and `puppy-bench-saboteur`, use Code
Puppy's existing `custom_openai` / `custom_anthropic` support, and point to the
corresponding role route. The entry's `name` remains the actual upstream model
name, so each role may select a different model and provider.

## External harness telemetry shim

The adapter also wraps every process in a benchmark `phase` span capturing
wall-clock, exit status, workspace diff stats, and optional self-reported usage.
The proxy adds request-level model telemetry. Tool-level detail remains
harness-dependent: a proxy sees model I/O, not local shell/file operations.
Leaderboards retain a fidelity flag so comparisons stay honest.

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
