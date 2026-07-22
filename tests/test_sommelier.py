"""Semantic classifier scoring and response validation tests."""

from puppy_bench.sourcing.sommelier import Classification, input_hash


def classification(**overrides) -> Classification:
    values = dict(
        issue_clarity=0.9,
        behavioral_change=0.9,
        testability=0.9,
        oracle_potential=0.9,
        sabotage_potential=0.9,
        scope_quality=0.9,
        external_service_risk=0.1,
        triviality_risk=0.1,
        primary_reason="bounded behavioral fix",
    )
    values.update(overrides)
    return Classification(**values)


def test_recommends_strong_candidate():
    result = classification()
    assert result.recommended
    assert result.utility_score > 0.8


def test_risks_can_veto_otherwise_strong_candidate():
    assert not classification(external_service_risk=0.9).recommended
    assert not classification(triviality_risk=0.9).recommended


def test_weak_candidate_not_recommended():
    result = classification(
        issue_clarity=0.3,
        behavioral_change=0.2,
        testability=0.4,
        oracle_potential=0.2,
        sabotage_potential=0.2,
        scope_quality=0.3,
    )
    assert not result.recommended


def test_evidence_hash_is_stable_and_sensitive():
    a = {"candidate": {"repo": "o/r"}, "files": [{"filename": "a.py"}]}
    b = {"files": [{"filename": "a.py"}], "candidate": {"repo": "o/r"}}
    assert input_hash(a) == input_hash(b)
    b["files"][0]["filename"] = "b.py"
    assert input_hash(a) != input_hash(b)
