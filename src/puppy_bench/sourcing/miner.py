"""GitHub GraphQL miner for recent PR/issue pairs.

Ref: docs/02-task-sourcing.md and issue #3.

Filters applied to every candidate:
- merged within the [window_min_days, window_max_days] window
- linked issue via closing keywords / timeline cross-references
- CI green at merge
- non-trivial diff (changed lines and file-count bounds)
- Python-only repo allowlist + popularity threshold
- tests present in the repo

Rate-limit strategy: GraphQL (cheap points), conditional requests via a local
candidate cache, and optional token rotation.
"""

from __future__ import annotations

import itertools
import json
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from puppy_bench.config import settings
from puppy_bench.models import CandidatePR

GRAPHQL_URL = "https://api.github.com/graphql"

_PR_QUERY = """
query($owner: String!, $name: String!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    stargazerCount
    pullRequests(states: MERGED, first: 50, after: $cursor,
                 orderBy: {field: UPDATED_AT, direction: DESC}) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number
        title
        body
        mergedAt
        baseRefName
        baseRefOid
        headRefOid
        changedFiles
        additions
        deletions
        commits(last: 1) {
          nodes { commit { statusCheckRollup { state } } }
        }
        closingIssuesReferences(first: 5) {
          nodes { number title body }
        }
      }
    }
  }
}
"""


class MinerError(RuntimeError):
    pass


def _parse_dt(raw: str) -> datetime:
    return datetime.fromisoformat(raw.replace("Z", "+00:00"))


class TokenPool:
    """Round-robin token rotation for rate-limit headroom."""

    def __init__(self, tokens: list[str]):
        if not tokens:
            raise MinerError("no GitHub token configured (PUPPY_BENCH_GITHUB_TOKEN)")
        self._cycle = itertools.cycle(tokens)

    def next(self) -> str:
        return next(self._cycle)


def passes_filters(c: CandidatePR, *, now: datetime | None = None) -> bool:
    """Pure filter logic - unit-testable without the network."""
    now = now or datetime.now(UTC)
    age = now - c.merged_at
    lo = timedelta(days=settings.window_min_days)
    hi = timedelta(days=settings.window_max_days)
    return (
        lo <= age <= hi
        and bool(c.issue_numbers)
        and c.ci_green
        and settings.min_changed_lines <= c.changed_lines <= settings.max_changed_lines
        and settings.min_changed_files <= c.changed_files <= settings.max_changed_files
        and c.stars >= settings.min_stars
        and (settings.max_stars is None or c.stars <= settings.max_stars)
        and c.has_tests
    )


def sample_batch(
    candidates: list[CandidatePR], n: int, seed: int
) -> list[CandidatePR]:
    """Seeded, deterministic per-batch sampling.

    Every Solver in a batch faces identical instances: the batch seed fully
    determines the sample (invariant #6, docs/11-threat-model.md).
    """
    ordered = sorted(candidates, key=lambda c: (c.repo, c.pr_number))
    rng = random.Random(seed)
    if n >= len(ordered):
        return ordered
    return rng.sample(ordered, n)


class Miner:
    def __init__(
        self,
        allowlist: list[str],
        cache_dir: Path | None = None,
        tokens: list[str] | None = None,
    ):
        self.allowlist = allowlist
        self.cache_dir = cache_dir or settings.data_dir / "candidate-cache"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._tokens = TokenPool(
            tokens or settings.github_tokens or [settings.github_token]
        )

    # -- cache ------------------------------------------------------------
    def _cache_path(self, repo: str) -> Path:
        return self.cache_dir / f"{repo.replace('/', '__')}.json"

    def _load_cache(self, repo: str) -> list[CandidatePR]:
        path = self._cache_path(repo)
        if not path.exists():
            return []
        return [CandidatePR.model_validate(c) for c in json.loads(path.read_text())]

    def _save_cache(self, repo: str, candidates: list[CandidatePR]) -> None:
        payload = [c.model_dump(mode="json") for c in candidates]
        self._cache_path(repo).write_text(json.dumps(payload, indent=2))

    # -- network ----------------------------------------------------------
    def _graphql(self, query: str, variables: dict) -> dict:
        resp = httpx.post(
            GRAPHQL_URL,
            json={"query": query, "variables": variables},
            headers={"Authorization": f"Bearer {self._tokens.next()}"},
            timeout=30.0,
        )
        resp.raise_for_status()
        data = resp.json()
        if "errors" in data:
            raise MinerError(str(data["errors"]))
        return data["data"]

    def _repo_has_tests(self, repo: str) -> bool:
        """Cheap heuristic: look for a tests dir via the contents API."""
        owner, name = repo.split("/")
        for probe in ("tests", "test"):
            resp = httpx.get(
                f"https://api.github.com/repos/{owner}/{name}/contents/{probe}",
                headers={"Authorization": f"Bearer {self._tokens.next()}"},
                timeout=30.0,
            )
            if resp.status_code == 200:
                return True
        return False

    def mine_repo(self, repo: str, max_pages: int = 4) -> list[CandidatePR]:
        """Mine one repo, merging results into the local candidate cache."""
        owner, name = repo.split("/")
        has_tests = self._repo_has_tests(repo)
        found: dict[int, CandidatePR] = {c.pr_number: c for c in self._load_cache(repo)}
        cursor: str | None = None
        oldest_allowed = datetime.now(UTC) - timedelta(days=settings.window_max_days + 5)

        for _ in range(max_pages):
            data = self._graphql(_PR_QUERY, {"owner": owner, "name": name, "cursor": cursor})
            repo_node = data["repository"]
            stars = repo_node["stargazerCount"]
            prs = repo_node["pullRequests"]
            for node in prs["nodes"]:
                if not node["mergedAt"]:
                    continue
                merged_at = _parse_dt(node["mergedAt"])
                if merged_at < oldest_allowed:
                    continue
                issues = node["closingIssuesReferences"]["nodes"]
                rollup_nodes = node["commits"]["nodes"]
                rollup = (
                    rollup_nodes[0]["commit"]["statusCheckRollup"] if rollup_nodes else None
                )
                candidate = CandidatePR(
                    repo=repo,
                    pr_number=node["number"],
                    title=node["title"],
                    body=node["body"] or "",
                    issue_numbers=[i["number"] for i in issues],
                    issue_texts=[
                        f"# {i['title']}\n\n{i['body'] or ''}" for i in issues
                    ],
                    base_ref=node["baseRefName"],
                    base_sha=node["baseRefOid"],
                    head_sha=node["headRefOid"],
                    merged_at=merged_at,
                    changed_files=node["changedFiles"],
                    additions=node["additions"],
                    deletions=node["deletions"],
                    ci_green=(rollup or {}).get("state") == "SUCCESS",
                    has_tests=has_tests,
                    stars=stars,
                )
                found[candidate.pr_number] = candidate
            if not prs["pageInfo"]["hasNextPage"]:
                break
            cursor = prs["pageInfo"]["endCursor"]

        merged = list(found.values())
        self._save_cache(repo, merged)
        return [c for c in merged if passes_filters(c)]

    def mine(self) -> list[CandidatePR]:
        candidates: list[CandidatePR] = []
        for repo in self.allowlist:
            candidates.extend(self.mine_repo(repo))
        return candidates
