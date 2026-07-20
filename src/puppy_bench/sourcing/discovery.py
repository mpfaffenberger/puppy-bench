"""Repo discovery via GitHub search: rotate the hunting grounds.

A fixed repo allowlist is enumerable - a benchmark-aware harness could
pre-study every repo on it. Instead, discover candidate repos per batch:

    language + star band (default 200..2000) + pushed recently + public

Mid-popularity repos are the sweet spot: enough engineering hygiene to
have tests and linked issues, obscure enough that solvers haven't
memorized their internals. The discovered repos then flow through the
existing Miner, which enforces the real candidate criteria (merge window,
linked issue, CI green, diff size, tests present) - search only feeds
the hopper.

Selection is seeded so a batch's repo pool is reproducible.
"""

from __future__ import annotations

import random
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import httpx

SEARCH_URL = "https://api.github.com/search/repositories"

#: injectable for tests: (url, params, token) -> parsed JSON dict
Fetch = Callable[[str, dict, str], dict]


class DiscoveryError(RuntimeError):
    pass


def parse_star_range(raw: str) -> tuple[int, int | None]:
    """'200..2000' -> (200, 2000); '100..' -> (100, None)."""
    try:
        lo_s, hi_s = raw.split("..")
        lo = int(lo_s)
        hi = int(hi_s) if hi_s else None
    except ValueError as exc:
        raise DiscoveryError(
            f"bad star range {raw!r}; expected e.g. 200..2000 or 100.."
        ) from exc
    if lo < 0 or (hi is not None and hi < lo):
        raise DiscoveryError(f"bad star range {raw!r}: need 0 <= lo <= hi")
    return lo, hi


def build_query(
    *,
    stars: tuple[int, int | None],
    language: str = "python",
    pushed_within_days: int = 60,
    now: datetime | None = None,
) -> str:
    since = ((now or datetime.now(UTC)) - timedelta(days=pushed_within_days)).date()
    star_query = f"stars:{stars[0]}..{stars[1]}" if stars[1] is not None else f"stars:>={stars[0]}"
    return (
        f"language:{language} {star_query} "
        f"pushed:>={since.isoformat()} archived:false is:public"
    )


def _default_fetch(url: str, params: dict, token: str) -> dict:
    resp = httpx.get(
        url,
        params=params,
        headers={"Authorization": f"Bearer {token}"},
        timeout=30.0,
    )
    resp.raise_for_status()
    return resp.json()


def discover_repos(
    token: str,
    *,
    n: int,
    seed: int,
    stars: tuple[int, int | None] = (100, None),
    language: str = "python",
    pushed_within_days: int = 60,
    pages: int = 3,
    fetch: Fetch = _default_fetch,
) -> list[str]:
    """Return ``n`` seeded-random 'owner/name' repos matching the band.

    Pages a few 100-item result sets (sorted by recent update, so the pool
    itself shifts batch to batch), then samples with the batch seed.
    """
    query = build_query(
        stars=stars, language=language, pushed_within_days=pushed_within_days
    )
    pool: list[str] = []
    seen: set[str] = set()
    for page in range(1, pages + 1):
        data = fetch(
            SEARCH_URL,
            {"q": query, "per_page": 100, "page": page, "sort": "updated"},
            token,
        )
        items = data.get("items", [])
        for item in items:
            name = item.get("full_name", "")
            if name and name not in seen:
                seen.add(name)
                pool.append(name)
        if len(items) < 100:
            break
    if not pool:
        raise DiscoveryError(f"github search returned no repos for: {query}")
    rng = random.Random(seed)
    if n >= len(pool):
        return sorted(pool)
    return sorted(rng.sample(pool, n))
