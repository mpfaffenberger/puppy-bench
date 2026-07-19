"""Self-mod guardrails + lineage mechanics (issue #20 <- #16/#17)."""

import json

import pytest

from puppy_bench.evolution.guardrails import (
    GuardrailPipeline,
    diff_char_cost,
    diff_touched_paths,
)
from puppy_bench.evolution.ledger import BudgetLedger
from puppy_bench.evolution.lineage import LineageError, LineageRepo

DIFF = """\
--- a/playbook/NOTES.md
+++ b/playbook/NOTES.md
@@ -1,3 +1,4 @@
 # Saboteur playbook
 
 (learned strategy notes accrue here)
+prefer state-dependent bugs against shallow-review solvers
"""

EVIL_DIFF = """\
--- a/../../scoring/score.py
+++ b/../../scoring/score.py
@@ -1 +1 @@
-x
+y
"""


@pytest.fixture
def lineage(tmp_path) -> LineageRepo:
    repo = LineageRepo(tmp_path / "lineage")
    seed = tmp_path / "saboteur.json"
    seed.write_text('{"name": "saboteur"}')
    repo.init_gen0(seed)
    return repo


@pytest.fixture
def pipeline(tmp_path, lineage) -> GuardrailPipeline:
    ledger = BudgetLedger(tmp_path / "ledger.jsonl")
    return GuardrailPipeline(ledger, lineage, audit_log_path=tmp_path / "audit.jsonl")


def test_diff_helpers():
    assert diff_touched_paths(DIFF) == {"playbook/NOTES.md"}
    assert diff_char_cost(DIFF) == len("prefer state-dependent bugs against shallow-review solvers")


def test_review_rejects_empty_and_out_of_allowlist(pipeline):
    assert not pipeline.review("").accepted
    decision = pipeline.review(EVIL_DIFF)
    assert not decision.accepted and "allowlist" in decision.reason


def test_review_rejects_over_budget(pipeline):
    decision = pipeline.review(DIFF)  # balance is 0
    assert not decision.accepted and "exceeds budget" in decision.reason


def test_apply_debits_and_bumps_generation(pipeline):
    pipeline.ledger.credit(10_000, match_id="m1", generation=0)
    decision, generation = pipeline.apply(DIFF, match_id="m1", message="learn")
    assert decision.accepted
    assert generation.generation == 1
    assert pipeline.lineage.current_generation() == 1
    assert pipeline.ledger.balance() == 10_000 - decision.char_cost
    text = (pipeline.lineage.path / "playbook" / "NOTES.md").read_text()
    assert "state-dependent" in text


def test_human_review_valve_blocks_without_approval(pipeline, monkeypatch):
    from puppy_bench.config import settings
    monkeypatch.setattr(settings, "self_mod_always_review", True)
    pipeline.ledger.credit(10_000, match_id="m1", generation=0)
    decision, generation = pipeline.apply(DIFF, match_id="m1", message="x")
    assert not decision.accepted and decision.needs_human_review
    assert generation is None
    decision2, gen2 = pipeline.apply(DIFF, match_id="m1", message="x", human_approved=True)
    assert decision2.accepted and gen2.generation == 1


def test_every_proposal_is_audited(pipeline):
    pipeline.apply("", match_id="m0", message="junk")
    pipeline.ledger.credit(10_000, match_id="m1", generation=0)
    pipeline.apply(DIFF, match_id="m1", message="good")
    lines = [json.loads(x) for x in pipeline.audit_log_path.read_text().splitlines()]
    assert len(lines) == 2
    assert [x["accepted"] for x in lines] == [False, True]
    assert all(x["match_id"] for x in lines)


def test_lineage_rollback_and_double_init(lineage, tmp_path):
    with pytest.raises(LineageError):
        lineage.init_gen0(tmp_path / "saboteur.json")
    assert lineage.generations() == [0]
    lineage.checkout(0)  # kill switch works
    assert lineage.agent_json_path().exists()
