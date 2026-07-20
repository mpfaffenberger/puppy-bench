# Task Sourcing

## Goal

Continuously mine fresh, high-quality PR/issue pairs from popular open-source
repositories, then reconstruct the exact workspace the PR author started from.

## Mining criteria

A candidate PR must satisfy:

| Criterion | Why |
|---|---|
| Merged within the last **0-60 days** | Recency window: regenerated per run, so nothing to memorize; fresher is safer |
| Linked to at least one issue | The issue text becomes the Solver's task description |
| CI was green at merge | Ensures the upstream test suite is trustworthy |
| Non-trivial diff (e.g. 20-800 changed lines, 1-15 files) | Too small = nothing to sabotage; too large = env/test noise dominates |
| Repository in the language allowlist (launch: **Python only**) | Sandbox env detection is the hardest part; constrain scope |
| Repository star band (default **200-2000**, discovered per batch via GitHub search) | Floor keeps engineering hygiene (tests, linked issues); ceiling steers away from famous repos solvers may have memorized. A rotating discovered pool is harder to benchmaxx than a fixed allowlist |
| Tests exist and can be discovered/run | Required by the Referee's stealth gate |

## Mining pipeline (`src/puppy_bench/sourcing/miner.py`)

1. Query GitHub GraphQL for merged PRs in allowlisted repos within the window.
2. Filter by criteria above; resolve linked issues (closes/fixes keywords and
   timeline cross-references).
3. Cache candidates locally (mining is rate-limited; sampling is cheap).
4. Randomly sample instances per eval batch with a recorded seed, so every
   Solver in a batch faces identical instances (paired comparisons).

Rate-limit strategy: GraphQL (fewer points per query than REST), conditional
requests, candidate cache, optional token rotation.

## Snapshot construction (`src/puppy_bench/sourcing/snapshot.py`)

For each sampled candidate:

1. **Clone at merge-base.** Compute `git merge-base BASE_BRANCH PR_HEAD` - the
   commit the author actually started from - and check it out. This is the
   honest "author's starting point", not the merge commit.
2. **Erase history.** Delete `.git` entirely. The Solver must not be able to
   discover the repo's real identity trivially via remotes/reflog, and must not
   diff against upstream history.
3. **Fresh init.** `git init` + initial commit of the pristine tree. This gives
   the Solver normal git tooling (diff/stash/bisect against the base) without
   leaking provenance.
4. **Apply the PR diff** as uncommitted changes (staged or unstaged - the
   Saboteur then edits on top of this).
5. **Record provenance privately**: `{repo, pr_number, issue_numbers, base_sha,
   head_sha, mined_at}` hashed and stored harness-side only. Published
   leaderboards can reveal instance hashes after the eval window closes.

## Leakage considerations

- The PR is public; a Solver may have seen it even within the window (e.g. via
  search tools). Mitigations:
  - Sandboxes run **network-isolated** during the solve phase.
  - The Saboteur may additionally apply cosmetic perturbation (identifier
    renames, comment rewording) to clean code so memorized text does not align
    byte-for-byte.
  - Recency window keeps pretraining exposure unlikely.
- Instance contents are not published until after the eval window; only hashes.
