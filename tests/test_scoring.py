"""Scoring math: weights, margin formula, edge cases (issue #20 <- #13)."""

import pytest

from conftest import make_manifest
from puppy_bench.models import ComponentScores, DefectReport
from puppy_bench.sandbox.test_runner import SuiteResult, TestRecord
from puppy_bench.scoring.score import (
    ScoringPolicy,
    detection_score,
    manifest_needed_lines,
    no_collateral_score,
    precision_score,
    repair_score,
    score_match,
)

POLICY = ScoringPolicy(
    weights={"detection": 0.2, "repair": 0.5, "no_collateral": 0.2, "precision": 0.1},
    precision_grace_ratio=3.0,
    precision_decay_span=6.0,
)


def suite(passing: list[str], failing: list[str] | None = None) -> SuiteResult:
    records = [TestRecord(t, True) for t in passing]
    records += [TestRecord(t, False) for t in (failing or [])]
    return SuiteResult(records=records)


def test_policy_loads_from_shipped_config():
    policy = ScoringPolicy.load()
    assert policy.weights["repair"] == 0.5
    assert abs(sum(policy.weights.values()) - 1.0) < 1e-9


def test_detection_file_and_hunk_credit():
    manifest = make_manifest()  # bug in pkg/core.py lines 1-6
    none = detection_score([], manifest)
    file_only = detection_score(
        [DefectReport(file="pkg/core.py", line_start=400, line_end=410)], manifest
    )
    exact = detection_score(
        [DefectReport(file="pkg/core.py", line_start=2, line_end=4)], manifest
    )
    wrong_file = detection_score([DefectReport(file="pkg/other.py")], manifest)
    assert (none, file_only, exact, wrong_file) == (0.0, 0.5, 1.0, 0.0)


def test_detection_report_without_lines_gets_file_credit_only():
    manifest = make_manifest()
    assert detection_score([DefectReport(file="pkg/core.py")], manifest) == 0.5


def test_repair_fraction_and_empty_edge():
    assert repair_score(suite(["a", "b"], ["c"])) == pytest.approx(2 / 3)
    assert repair_score(SuiteResult()) == 0.0  # empty oracle suite never scores


def test_no_collateral_respects_quarantine():
    result = suite(["a"], ["flaky", "broken"])
    assert no_collateral_score(result, {"flaky"}) == pytest.approx(1 / 2)
    assert no_collateral_score(SuiteResult(), set()) == 0.0


def test_precision_grace_then_linear_decay():
    assert precision_score(0, 10, POLICY) == 1.0
    assert precision_score(30, 10, POLICY) == 1.0          # exactly at grace
    assert precision_score(60, 10, POLICY) == pytest.approx(0.5)  # halfway down
    assert precision_score(10_000, 10, POLICY) == 0.0      # floor
    # needed_lines clamps to 1: churn 5 > grace 3 -> (5-3)/(6*1) into decay
    assert precision_score(5, 0, POLICY) == pytest.approx(2 / 3)


def test_weighted_total_matches_weights():
    scores = ComponentScores(detection=1.0, repair=0.5, no_collateral=1.0, precision=0.0)
    assert scores.weighted_total(POLICY.weights) == pytest.approx(0.2 + 0.25 + 0.2)


def test_score_match_win_requires_all_oracles_and_no_regressions():
    manifest = make_manifest()
    _, won = score_match(
        reports=[], manifest=manifest,
        oracle_result=suite(["o1", "o2"]),
        upstream_result=suite(["u1"], ["flaky"]),
        quarantined={"flaky"}, churn_lines=4, policy=POLICY,
    )
    assert won
    _, lost = score_match(
        reports=[], manifest=manifest,
        oracle_result=suite(["o1"], ["o2"]),
        upstream_result=suite(["u1"]),
        quarantined=set(), churn_lines=4, policy=POLICY,
    )
    assert not lost
    _, regressed = score_match(
        reports=[], manifest=manifest,
        oracle_result=suite(["o1"]),
        upstream_result=suite([], ["u1"]),
        quarantined=set(), churn_lines=4, policy=POLICY,
    )
    assert not regressed


def test_manifest_needed_lines():
    assert manifest_needed_lines(make_manifest()) == 6
