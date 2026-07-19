# Saboteur Self-Modification

This is the GAN dynamic: the benchmark hardens itself in response to exactly
the capabilities that beat it.

## The economy

| Event | Effect |
|---|---|
| Solver wins a match (fixes the sabotage) | Saboteur earns self-mod budget: **200 chars base**, scaled by margin of defeat |
| Saboteur wins (Solver fails) | No budget earned - winning strategies need no change |
| Referee rejects a sabotage | No budget, but the rejection reason is recorded as free learning signal |

Margin scaling (initial formula, tunable):

```
credit = 200 * (0.5 + 0.5 * margin)
margin in [0, 1]: derived from solver's cost/time relative to batch medians
                  (fast, cheap solver win -> margin near 1 -> bigger credit)
```

Budget is tracked in an **append-only ledger** (`src/puppy_bench/evolution/ledger.py`).
Credits and debits reference match ids; the ledger is auditable end-to-end.

## What "full self-modification" means here

The Saboteur may spend budget to edit, within its lineage repo:

- Its own system prompt / JSON agent definition (`agents/saboteur.json`)
- Its strategy playbook files (bug taxonomy, heuristics, notes-to-self)
- Its own driver-side helper code and tool configurations

Budget accounting: the **applied diff** (unified diff, added + removed chars)
is measured against remaining budget. Overdraft is rejected atomically - the
whole self-mod either fits or is refused.

## The self-reflection step

After each batch, the Saboteur runs a reflection pass with:

- Awareness of its own current system prompt and tooling (it reads its own
  lineage repo)
- **Its own match telemetry**: Logfire-derived summaries of which sabotages
  died at the Referee gate and why, which bug classes got fixed fastest, and
  what winning Solvers' tool-call sequences looked like
  (see [09-observability.md](09-observability.md))

This is far richer learning signal than bare win/loss, and it costs no extra
plumbing because telemetry already exists.

It then proposes a self-modification diff, which the harness validates
(guardrails below), debits, applies, and commits.

## Lineage (`src/puppy_bench/evolution/lineage.py`)

- The Saboteur's prompt, playbook, and helper code live in a dedicated git
  repository (separate from puppy-bench's own repo).
- Every applied self-mod = one commit, tagged `gen-N`.
- Generations are diffable, revertible, and independently rated
  (each generation is a distinct player in the rating system).
- Rollback to any generation is a git checkout - the kill switch is trivial.

## Guardrails (enforced outside the Saboteur's process)

1. **Immutable paths.** The Saboteur can never modify: the Referee, scoring
   code, the ledger, rating logic, sandbox policy, or these guardrails. Path
   allowlist enforced by the harness applying the diff - the Saboteur only
   *proposes* diffs; it never holds write access to anything but its sandbox
   workspace.
2. **Execution containment.** Saboteur-authored code (including self-modified
   helper code) executes only inside sandbox containers, network-off.
3. **Character budget** enforced at diff-apply time by the harness, from ledger
   state the Saboteur cannot write.
4. **Audit log.** Every proposed diff (accepted or rejected) is retained with
   its match provenance; the lineage repo plus ledger reconstructs the entire
   evolution history.
5. **Human review valve.** Config flag to require manual approval of self-mods
   above a size threshold, or entirely, during early operation.
6. **No self-scoring.** The wireheading vector - editing its own score, budget,
   or the gate that judges it - is structurally closed by (1) and (3), not by
   trust or prompting.

## Failure modes to watch (see also [11-threat-model.md](11-threat-model.md))

- **Degenerate convergence**: Saboteur collapses onto one bug class that
  temporarily stumps solvers. Mitigation: diversity pressure in scoring
  (stump-rate per bug class decays with reuse) - candidate future work.
- **Prompt-injection sabotage**: hiding instructions in the workspace to
  manipulate the Solver. Mitigation: Referee scope/integrity checks flag
  non-code prose additions; policy decision to void such sabotages.
- **Budget hoarding**: saving budget across many generations for one large
  rewrite. Not obviously bad - allowed initially, monitored via ledger.
