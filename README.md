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
drift across time. Full telemetry - every tool call, every token, including
Anthropic cache read/write accounting - flows through
[Logfire](https://logfire.pydantic.dev) and is SQL-queryable after the fact.

## Status

**Design phase.** Nothing runs yet. The full design lives in [`docs/`](docs/):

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

## Stack

Python / Docker / [code-puppy](https://github.com/mpfaffenberger/code_puppy)
as the agent SDK (100+ providers) / Logfire for observability / TrueSkill for
ratings.

## License

See [LICENSE](LICENSE).
