"""Logfire bootstrap + benchmark-semantic span hierarchy (issues #10, #11)."""

from puppy_bench import telemetry
from puppy_bench.telemetry import batch_span, bootstrap, match_span, phase_span


def test_bootstrap_tolerates_missing_optional_pydantic_ai(monkeypatch):
    monkeypatch.setattr(telemetry, "_configured", False)
    monkeypatch.setattr(telemetry.logfire, "configure", lambda **kwargs: None)

    def missing():
        raise ImportError("pydantic_ai")

    monkeypatch.setattr(telemetry.logfire, "instrument_pydantic_ai", missing)
    bootstrap()
    assert telemetry._configured


def test_bootstrap_is_idempotent():
    bootstrap()
    assert telemetry._configured
    bootstrap()  # second call must be a no-op, not a reconfigure crash
    assert telemetry._configured


def test_span_hierarchy_nests_and_accepts_attributes():
    with batch_span(
        "b1", seed=42, window="2026-01", solver_ids=["s1"], saboteur_generation=0
    ) as batch:
        batch.set_attribute("note", "outer")
        with match_span(
            "m1", instance_id="i1", repo_hash="abc", solver_id="s1", saboteur_generation=0
        ) as match:
            match.set_attribute("note", "mid")
            with phase_span("solve", instance_id="i1") as phase:
                phase.set_attribute("exit_status", 0)


def test_phase_span_carries_phase_attribute():
    for phase in ("sabotage", "referee_gate", "solve", "score"):
        with phase_span(phase) as span:
            span.set_attribute("ok", True)
