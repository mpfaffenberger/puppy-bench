"""Stretch layers: diversity pressure (#25), population pool (#23), IRT (#22)."""

import random

import pytest

from conftest import make_manifest, make_result
from puppy_bench.evolution.diversity import (
    adjusted_credit,
    class_usage,
    diversity_factor,
)
from puppy_bench.evolution.population import PopulationPool
from puppy_bench.models import BugClass
from puppy_bench.scoring.irt import fit_2pl, responses_from_results
from puppy_bench.scoring.ratings import RatingBook, saboteur_player_id

# -- issue #25: bug-class diversity pressure -------------------------------


def test_class_usage_counts_across_manifests():
    usage = class_usage(
        [
            make_manifest("i1", bug_class=BugClass.BOUNDARY),
            make_manifest("i2", bug_class=BugClass.BOUNDARY),
            make_manifest("i3", bug_class=BugClass.CACHING),
        ]
    )
    assert usage[BugClass.BOUNDARY] == 2 and usage[BugClass.CACHING] == 1


def test_diversity_factor_decays_with_reuse():
    assert diversity_factor(0) == 1.0
    assert diversity_factor(5) == pytest.approx(0.5)  # one half-life
    assert diversity_factor(10) == pytest.approx(0.25)
    factors = [diversity_factor(n) for n in range(20)]
    assert factors == sorted(factors, reverse=True)  # strictly non-increasing
    assert all(f > 0 for f in factors)


def test_adjusted_credit_punishes_grinding_one_class():
    fresh = make_manifest("i1", bug_class=BugClass.STATE_DEPENDENT)
    ground = make_manifest("i2", bug_class=BugClass.BOUNDARY)
    usage = class_usage([make_manifest(f"x{n}") for n in range(10)])  # boundary x10
    assert adjusted_credit(200, fresh, usage) == 200
    assert adjusted_credit(200, ground, usage) == 50  # 200 * 0.25


# -- issue #23: saboteur population pool -----------------------------------


@pytest.fixture
def book(tmp_path) -> RatingBook:
    book = RatingBook(tmp_path / "ratings.json")
    for gen, mu in ((0, 30.0), (1, 20.0), (2, 28.0)):
        rating = book.get(saboteur_player_id(gen))
        rating.mu, rating.sigma = mu, 1.0
    return book


def test_pool_size_must_be_positive(book):
    with pytest.raises(ValueError):
        PopulationPool(book, size=0)


def test_active_pool_keeps_top_rated_plus_newest(book):
    pool = PopulationPool(book, size=2)
    # gen-3 is brand new (default rating, low conservative) but must stay in
    assert pool.active_pool([0, 1, 2, 3]) == [0, 3]
    assert pool.active_pool([]) == []


def test_pool_size_one_degrades_to_single_lineage(book):
    pool = PopulationPool(book, size=1)
    assert pool.active_pool([0, 1, 2]) == [2]  # newest always survives


def test_tournament_selects_best_of_sample(book):
    pool = PopulationPool(book, size=3)
    rng = random.Random(7)
    picks = {pool.tournament_select([0, 1, 2], k=3, rng=rng) for _ in range(20)}
    # k == pool size -> deterministic best-rated member (gen-0, mu=30)
    assert picks == {0}
    with pytest.raises(ValueError):
        pool.tournament_select([])


# -- issue #22: 2PL IRT scoring layer --------------------------------------


def synthetic_responses():
    """strong beats everything; mid solves only the easy item; weak none."""
    outcomes = {
        ("strong", "easy"): True,
        ("strong", "hard"): True,
        ("mid", "easy"): True,
        ("mid", "hard"): False,
        ("weak", "easy"): False,
        ("weak", "hard"): False,
    }
    return outcomes


def test_responses_from_results_skips_unrated():
    results = [
        make_result("m1", solver_id="s1", instance_id="i1", won=True),
        make_result("m2", solver_id="s2", instance_id="i1", rated=False),
    ]
    assert responses_from_results(results) == {("s1", "i1"): True}


def test_fit_recovers_ability_and_difficulty_ordering():
    fit = fit_2pl(synthetic_responses())
    assert fit.ability["strong"] > fit.ability["mid"] > fit.ability["weak"]
    assert fit.difficulty["hard"] > fit.difficulty["easy"]
    for (s, i), won in synthetic_responses().items():
        p = fit.predict(s, i)
        assert 0.0 < p < 1.0
        assert (p > 0.5) == won  # fitted model reproduces every outcome


def test_fit_improves_log_likelihood_over_flat_start():
    responses = synthetic_responses()
    flat = fit_2pl(responses, iterations=0)
    fitted = fit_2pl(responses)
    assert fitted.log_likelihood(responses) > flat.log_likelihood(responses)


def test_discrimination_stays_clamped_positive():
    fit = fit_2pl(synthetic_responses(), a_bounds=(0.25, 3.0))
    assert all(0.25 <= a <= 3.0 for a in fit.discrimination.values())
