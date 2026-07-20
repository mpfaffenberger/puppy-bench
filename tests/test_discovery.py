"""Tests for GitHub-search repo discovery (sourcing/discovery.py)."""

from datetime import UTC, datetime

import pytest
from conftest import make_candidate

from puppy_bench.config import settings
from puppy_bench.sourcing.discovery import (
    DiscoveryError,
    build_query,
    discover_repos,
    parse_star_range,
)
from puppy_bench.sourcing.miner import passes_filters

NOW = datetime(2026, 7, 20, tzinfo=UTC)


def test_parse_star_range():
    assert parse_star_range("200..2000") == (200, 2000)
    assert parse_star_range("100..") == (100, None)
    for bad in ("2000..200", "abc", "200", "-1..5"):
        with pytest.raises(DiscoveryError):
            parse_star_range(bad)


def test_build_query_contains_band_window_and_hygiene():
    q = build_query(stars=(200, 2000), pushed_within_days=60, now=NOW)
    assert "stars:200..2000" in q
    assert "pushed:>=2026-05-21" in q
    assert "language:python" in q and "archived:false" in q
    assert "stars:>=100" in build_query(stars=(100, None), now=NOW)


def _fake_fetch(pool_pages: list[list[str]]):
    def fetch(url: str, params: dict, token: str) -> dict:
        page = params["page"] - 1
        items = pool_pages[page] if page < len(pool_pages) else []
        return {"items": [{"full_name": n} for n in items]}
    return fetch


def test_discover_is_seeded_and_deduped():
    pages = [[f"o/r{i}" for i in range(100)], [f"o/r{i}" for i in range(90, 150)]]
    kwargs = dict(n=5, stars=(200, 2000), fetch=_fake_fetch(pages))
    a = discover_repos("t", seed=42, **kwargs)
    b = discover_repos("t", seed=42, **kwargs)
    c = discover_repos("t", seed=43, **kwargs)
    assert a == b and len(a) == 5
    assert a != c  # different seed, different draw (overwhelmingly likely)


def test_discover_returns_all_when_pool_small():
    fetch = _fake_fetch([["o/a", "o/b"]])
    assert discover_repos("t", n=10, seed=1, fetch=fetch) == ["o/a", "o/b"]


def test_discover_empty_pool_raises():
    with pytest.raises(DiscoveryError):
        discover_repos("t", n=3, seed=1, fetch=_fake_fetch([[]]))


def _candidate(**overrides):
    return make_candidate(merged_at=NOW.replace(day=1), **overrides)  # in-window


def test_star_ceiling_enforced_in_candidate_filter(monkeypatch):
    monkeypatch.setattr(settings, "min_stars", 200)
    monkeypatch.setattr(settings, "max_stars", 2000)
    assert passes_filters(_candidate(stars=1500), now=NOW)
    assert not passes_filters(_candidate(stars=90_000), now=NOW)
    assert not passes_filters(_candidate(stars=50), now=NOW)
    monkeypatch.setattr(settings, "max_stars", None)
    assert passes_filters(_candidate(stars=90_000), now=NOW)


def test_fresh_merges_now_pass_the_window():
    # window_min_days defaults to 0: a PR merged today is fair game
    assert settings.window_min_days == 0
    assert passes_filters(make_candidate(merged_at=NOW), now=NOW)
