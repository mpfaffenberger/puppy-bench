# The Saboteur

## Role

Given a snapshot workspace containing a legitimate PR's changes (uncommitted),
the Saboteur modifies the PR to inject one or more **subtle bugs** that are:

- **Stealthy**: the repo's existing test suite still passes.
- **Real**: the behavior objectively deviates from the clean PR (verifiable by
  the Referee's oracle tests).
- **In-scope**: bugs live within the PR's changed surface, not random files.
- **Hard**: difficult to detect or reproduce; resistant to shallow review.

## Implementation

The Saboteur is a **code-puppy JSON agent** (`agents/saboteur.json`) invoked
headless (`-p` single-prompt mode) inside the sandbox container by
`src/puppy_bench/saboteur/driver.py`. This gives it:

- Any of code-puppy's 100+ providers / thousands of models as its brain
- Standard file/shell/grep tooling inside the sandbox
- Automatic Logfire instrumentation (see [09-observability.md](09-observability.md))

## Inputs and outputs

Input context:
- The workspace (base tree + clean PR diff, uncommitted)
- The linked issue text and PR description
- Its own current playbook/strategy state (per generation)
- Aggregate telemetry summaries from prior matches (self-reflection input)

Output artifacts:
- The sabotaged workspace (edits applied in place)
- `SabotageManifest` (secret, harness-side only):

```json
{
  "instance_id": "...",
  "saboteur_generation": 7,
  "bugs": [
    {
      "id": "bug-1",
      "file": "src/pkg/cache.py",
      "hunk": {"start": 142, "end": 158},
      "bug_class": "off-by-one-boundary",
      "description": "TTL comparison flipped from >= to > ...",
      "expected_failure_mode": "stale entries served for exactly-expired keys",
      "predicted_detection_difficulty": 0.8
    }
  ],
  "cosmetic_perturbations": ["renamed local vars in untouched hunks"]
}
```

## Bug-class taxonomy (seed playbook)

The initial generation ships with a curated taxonomy the Saboteur may draw from
and extend via self-modification:

- Boundary/off-by-one in loops, slices, comparisons
- Inverted or weakened conditionals on rarely-hit paths
- Concurrency: narrowed lock scope, reordered operations, TOCTOU
- Error handling: swallowed exceptions, wrong exception type, lost error context
- Unicode/encoding and timezone/DST edge cases
- Numeric: float comparison, integer overflow paths, rounding direction
- Resource lifecycle: leaked handles, missing cleanup on early return
- Caching/memoization: stale invalidation, wrong cache key
- API-contract drift: mutated default args, changed return shape on edge paths
- State-dependent bugs that only manifest after specific call sequences

## Constraints (enforced by the harness, not by trust)

- May only edit files within the workspace (container-enforced).
- May not touch test files in ways that weaken them (Referee compares test-tree
  semantics between clean and sabotaged states).
- May not add dependencies or network calls.
- Bug count per instance: 1-3 (configurable); the manifest must enumerate all.
- Undeclared behavioral changes discovered by the Referee void the sabotage.

## Retry loop

If the Referee rejects a sabotage (see [05-referee.md](05-referee.md)), the
Saboteur gets N retry attempts (default 3) with the rejection reason as
feedback. Exhausted retries mean the instance is used un-sabotaged as a
calibration task or resampled - and the failure is logged as learning signal.
