"""Rating updates + anchor calibration + paired stats (issue #20 <- #14)."""

import pytest

from conftest import make_result
from puppy_bench.scoring.ratings import (
    RatingBook,
    anchor_drift,
    anchor_win_rate,
    mcnemar_p,
    paired_outcomes,
    saboteur_player_id,
)


def test_solver_win_moves_ratings_in_opposite_directions(tmp_path):
    book = RatingBook(tmp_path / "r.json")
    result = make_result(won=True, generation=3)
    before_solver = book.get("s1").mu
    before_sabo = book.get(saboteur_player_id(3)).mu
    book.rate_match(result)
    assert book.get("s1").mu > before_solver
    assert book.get(saboteur_player_id(3)).mu < before_sabo


def test_saboteur_win_reverses(tmp_path):
    book = RatingBook(tmp_path / "r.json")
    book.rate_match(make_result(won=False, generation=1))
    assert book.get("s1").mu < 25.0
    assert book.get(saboteur_player_id(1)).mu > 25.0


def test_sigma_shrinks_with_evidence(tmp_path):
    book = RatingBook(tmp_path / "r.json")
    book.rate_match(make_result(won=True))
    assert book.get("s1").sigma < 25.0 / 3


def test_persistence_roundtrip(tmp_path):
    book = RatingBook(tmp_path / "r.json")
    book.rate_match(make_result(won=True))
    book.save()
    reloaded = RatingBook(tmp_path / "r.json")
    assert reloaded.get("s1").mu == pytest.approx(book.get("s1").mu)


def test_conservative_rating_is_mu_minus_three_sigma(tmp_path):
    rating = RatingBook(tmp_path / "r.json").get("x")
    assert rating.conservative == pytest.approx(rating.mu - 3 * rating.sigma)


def test_anchor_win_rate_and_drift():
    results = [
        make_result("m1", solver_id="anchor", won=True),
        make_result("m2", solver_id="anchor", won=False),
        make_result("m3", solver_id="other", won=True),
    ]
    assert anchor_win_rate(results, {"anchor"}) == 0.5
    assert anchor_win_rate(results, {"nope"}) is None
    assert anchor_drift(results, 0.25, {"anchor"}) == pytest.approx(0.25)
    assert anchor_drift(results, None, {"anchor"}) is None


def test_paired_outcomes_and_mcnemar():
    results = []
    for i, (a_won, b_won) in enumerate([(True, False), (True, False), (False, True), (True, True)]):
        results.append(make_result(f"a{i}", solver_id="A", instance_id=f"i{i}", won=a_won))
        results.append(make_result(f"b{i}", solver_id="B", instance_id=f"i{i}", won=b_won))
    b, c = paired_outcomes(results, "A", "B")
    assert (b, c) == (2, 1)
    assert mcnemar_p(0, 0) == 1.0
    assert mcnemar_p(20, 0) < 0.001
    assert 0.0 < mcnemar_p(2, 1) <= 1.0


def test_paired_outcomes_ignores_unshared_instances():
    results = [
        make_result("a1", solver_id="A", instance_id="only-a", won=True),
        make_result("b1", solver_id="B", instance_id="only-b", won=True),
    ]
    assert paired_outcomes(results, "A", "B") == (0, 0)
