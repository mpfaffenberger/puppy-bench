"""Miner filters + window logic (issue #20 <- #3)."""

from datetime import UTC, datetime, timedelta

from conftest import make_candidate
from puppy_bench.config import settings
from puppy_bench.sourcing.miner import passes_filters, sample_batch

NOW = datetime(2026, 1, 15, tzinfo=UTC)


def _merged(days_ago: int) -> datetime:
    return NOW - timedelta(days=days_ago)


def test_happy_path_passes():
    assert passes_filters(make_candidate(merged_at=_merged(45)), now=NOW)


def test_window_bounds_inclusive():
    assert passes_filters(make_candidate(merged_at=_merged(settings.window_min_days)), now=NOW)
    assert passes_filters(make_candidate(merged_at=_merged(settings.window_max_days)), now=NOW)


def test_fresh_accepted_too_old_rejected():
    # window floor is 0: brand-new merges are in (fresher = less leakage)
    assert passes_filters(make_candidate(merged_at=_merged(5)), now=NOW)
    assert not passes_filters(make_candidate(merged_at=_merged(200)), now=NOW)


def test_requires_linked_issue_and_green_ci():
    assert not passes_filters(make_candidate(merged_at=_merged(45), issue_numbers=[]), now=NOW)
    assert not passes_filters(make_candidate(merged_at=_merged(45), ci_green=False), now=NOW)


def test_diff_size_bounds():
    tiny = make_candidate(merged_at=_merged(45), additions=5, deletions=5)
    huge = make_candidate(merged_at=_merged(45), additions=5000, deletions=0)
    many_files = make_candidate(merged_at=_merged(45), changed_files=99)
    assert not passes_filters(tiny, now=NOW)
    assert not passes_filters(huge, now=NOW)
    assert not passes_filters(many_files, now=NOW)


def test_popularity_and_tests_required():
    assert not passes_filters(make_candidate(merged_at=_merged(45), stars=3), now=NOW)
    assert not passes_filters(make_candidate(merged_at=_merged(45), has_tests=False), now=NOW)


def test_sample_batch_is_seed_deterministic():
    pool = [make_candidate(pr_number=n) for n in range(30)]
    a = sample_batch(pool, 10, seed=42)
    b = sample_batch(list(reversed(pool)), 10, seed=42)  # order-independent
    assert [c.pr_number for c in a] == [c.pr_number for c in b]
    c = sample_batch(pool, 10, seed=43)
    assert [x.pr_number for x in a] != [x.pr_number for x in c]


def test_sample_batch_returns_all_when_n_exceeds_pool():
    pool = [make_candidate(pr_number=n) for n in range(3)]
    assert len(sample_batch(pool, 10, seed=1)) == 3
