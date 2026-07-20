# puppy-bench

An adversarial, self-hardening SWE benchmark that is very difficult to
benchmaxx.

## The idea

Static benchmarks leak into training data and get gamed. puppy-bench has no
static dataset. Instead, two agents play a GAN-inspired game on *fresh* tasks
mined from real open-source activity:

- **The Saboteur** picks a recent (30-60 day old) pull-request/issue pair from
  a popular GitHub repo, reconstructs the workspace exactly as the PR author
  started it (history stripped, fresh git), and injects subtle bugs into the
  PR's changes - stealthy enough that the existing test suite still passes.
- **The Solver** - the model/harness under evaluation - gets the sabotaged
  workspace and the original issue, and must find and fix the injected defects.
- **The Referee** keeps the game fair: sabotage only counts if it is stealthy,
  objectively detectable, and in-scope, verified via hidden oracle tests.

When a Solver wins, the Saboteur earns a character-budgeted self-modification
allowance (base: 200 chars per loss) and evolves - prompt, playbook, even its
own tooling - within hard structural guardrails. The benchmark gets harder in
response to exactly the capabilities that beat it.

Scoring uses TrueSkill-style ratings over matches (both Solvers *and* Saboteur
generations are rated players), with anchor solvers calibrating difficulty
drift across time. Full telemetry - model requests/responses, tokens, cache accounting, and
benchmark phase metadata - flows through
[Logfire](https://logfire.pydantic.dev) and is SQL-queryable after the fact.

## Bring any agent harness

puppy-bench is **not tied to Code Puppy**. Solver definitions are declarative
CLI commands, so the evaluated harness may be Claude Code, Codex, Aider,
OpenHands, Code Puppy, or your cousin's 900-line Bash agent. If it can run in a
container/workspace and its OpenAI- or Anthropic-compatible API base URL is
configurable, it can be observed uniformly.

A harness-neutral proxy sidecar exposes four role/protocol routes:

```text
/solver/openai/...       /solver/anthropic/...
/saboteur/openai/...     /saboteur/anthropic/...
```

Set `PUPPY_BENCH_LLM_PROXY_URL=http://puppy-bench-proxy:8080` and production
runners automatically inject `OPENAI_BASE_URL`, `OPENAI_API_BASE`,
`ANTHROPIC_BASE_URL`, and `ANTHROPIC_API_URL`. Requests, responses, SSE streams,
usage, model, protocol, and benchmark role are recorded as Logfire spans;
credentials are forwarded but never attached to telemetry.

```bash
# Run directly.
LOGFIRE_TOKEN=... puppy-bench proxy --host 0.0.0.0 --port 8080

# Or run the supplied Python 3.14 sidecar with Podman (Docker syntax is the same).
podman network create puppy-bench 2>/dev/null || true
podman build -t puppy-bench-llm-proxy -f containers/llm-proxy.Dockerfile .
podman run --rm --name puppy-bench-proxy --network puppy-bench \
  -e LOGFIRE_TOKEN \
  -e PUPPY_BENCH_PROXY_MODELS_FILE=/root/.puppy_bench/proxy_models.json \
  -v ~/.code_puppy/extra_models.json:/root/.puppy_bench/proxy_models.json:ro \
  puppy-bench-llm-proxy
export PUPPY_BENCH_LLM_PROXY_URL=http://puppy-bench-proxy:8080
```

Put agent containers on the same `puppy-bench` network. Only the proxy needs
provider egress; agent API keys are forwarded, while authentication headers are
excluded from Logfire attributes. Solver and Saboteur upstreams can be set
independently with the `PUPPY_BENCH_PROXY_<ROLE>_<PROTOCOL>_UPSTREAM` variables.

The proxy can load Code Puppy's model format directly. Mount
`~/.code_puppy/extra_models.json` as the file named by
`PUPPY_BENCH_PROXY_MODELS_FILE`; supported `custom_openai`,
`custom_openai_responses`, and `custom_anthropic` entries appear at
`GET /v1/models` and become model-routed upstreams. `$ENV_VAR` API keys and
headers in the JSON resolve inside the proxy container, so pass only the
referenced provider secrets there—not to adversarial agent containers.
OAuth-native entries require their provider's refresh adapter and are skipped.

For Code Puppy agents, puppy-bench can separately generate a minimal role-local
`extra_models.json` pointing at the proxy. Mount that generated directory into
the agent rather than your whole real `~/.code_puppy`; benchmark containers do
not need your OAuth tokens, history, or plugins lounging around within biting
distance.

Harnesses with hard-coded provider hosts need their own adapter or an explicit
MITM setup; puppy-bench does not install surprise TLS certificates because we
are benchmark engineers, not raccoons committing wire fraud.

## Status

**Runnable prototype.** Unit, end-to-end lifecycle, real-container, live-agent,
and real-GitHub flow components exist. The design and remaining hardening work
live in [`docs/`](docs/):

| Doc | Contents |
|---|---|
| [00-overview](docs/00-overview.md) | Vision, core loop, anti-benchmaxx philosophy |
| [01-architecture](docs/01-architecture.md) | Components, data flow, tech stack |
| [02-task-sourcing](docs/02-task-sourcing.md) | GitHub mining and snapshot construction |
| [03-sandbox](docs/03-sandbox.md) | Docker runtime, env detection, test running |
| [04-saboteur](docs/04-saboteur.md) | Adversary design and sabotage manifest |
| [05-referee](docs/05-referee.md) | Validity gate and oracle test generation |
| [06-solver-harness](docs/06-solver-harness.md) | Plugging in the harness under evaluation |
| [07-scoring-and-ratings](docs/07-scoring-and-ratings.md) | Layered scoring, ratings, leaderboards |
| [08-self-modification](docs/08-self-modification.md) | Budget economy, lineage, guardrails |
| [09-observability](docs/09-observability.md) | Logfire telemetry and analysis |
| [10-roadmap](docs/10-roadmap.md) | Build phases |
| [11-threat-model](docs/11-threat-model.md) | Gaming vectors and mitigations |

## Hosted vetted-PR catalog

A continuous worker on `code-puppy.dev` discovers active Python repositories
with **100+ stars** (no ceiling), mines merged PR/issue pairs from the last
0-60 days, then deep-vets candidates by rebuilding their environment and
running the clean test suite in a container. Accepted PRs are stored in
PostgreSQL and exposed through a read-only API:

```text
https://code-puppy.dev/api/bench/health
https://code-puppy.dev/api/bench/v1/stats
https://code-puppy.dev/api/bench/v1/repos?status=good
https://code-puppy.dev/api/bench/v1/prs?status=good
https://code-puppy.dev/api/bench/v1/prs/random?seed=42
https://code-puppy.dev/api/bench/docs
```

`run_batch.py` consumes this catalog first and falls back to local prospecting
or cold GitHub discovery while the pantry is warming. Pushes to `main` run the
full test suite and deploy the API/worker through GitHub Actions.

## Stack

Python / OCI containers (Docker or Podman) / arbitrary CLI agent harnesses /
OpenAI+Anthropic-compatible telemetry proxy / Logfire for observability /
TrueSkill for ratings. Code Puppy is the reference harness, not a requirement.

## License

See [LICENSE](LICENSE).
