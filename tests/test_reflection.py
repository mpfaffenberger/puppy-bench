"""Telemetry-fed self-reflection pass (issue #18)."""

import pytest

from conftest import make_manifest, make_result
from puppy_bench.evolution.guardrails import GuardrailPipeline
from puppy_bench.evolution.ledger import BudgetLedger
from puppy_bench.evolution.lineage import LineageRepo
from puppy_bench.evolution.reflection import (
    bug_class_summary,
    build_telemetry_summary,
    extract_diff,
    gate_rejection_summary,
    reflect,
    reflect_and_propose,
    winning_solver_summary,
)
from puppy_bench.models import BugClass, RefereeVerdict
from puppy_bench.sandbox.docker_env import ContainerResult

PLAYBOOK_DIFF = """\
--- a/playbook/NOTES.md
+++ b/playbook/NOTES.md
@@ -1,3 +1,4 @@
 # Saboteur playbook
 
 (learned strategy notes accrue here)
+lean into concurrency bugs; boundary flips get fixed in minutes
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
    ledger.credit(10_000, match_id="seed", generation=0)
    return GuardrailPipeline(ledger, lineage, audit_log_path=tmp_path / "audit.jsonl")


# -- harness-prepared summaries --------------------------------------------


def test_gate_rejection_summary_counts_and_samples():
    results = [
        make_result("m1", verdict=RefereeVerdict.REJECTED_STEALTH, rated=False),
        make_result("m2", verdict=RefereeVerdict.REJECTED_STEALTH, rated=False),
        make_result("m3"),
    ]
    text = gate_rejection_summary(results, {"m1": "upstream suite fails"})
    assert "2/3" in text and "rejected-stealth: 2" in text
    assert "upstream suite fails" in text
    assert "No sabotages were rejected" in gate_rejection_summary([make_result("m3")])


def test_bug_class_summary_reports_fix_rates():
    manifests = {
        "i1": make_manifest("i1", bug_class=BugClass.BOUNDARY),
        "i2": make_manifest("i2", bug_class=BugClass.CONCURRENCY),
    }
    results = [
        make_result("m1", instance_id="i1", won=True, wall_clock=30.0),
        make_result("m2", instance_id="i2", won=False),
    ]
    text = bug_class_summary(results, manifests)
    assert "boundary: fixed 1/1" in text and "30s" in text
    assert "concurrency: fixed 0/1" in text and "n/a" in text
    assert "No rated matches" in bug_class_summary([], {})


def test_winning_solver_summary_includes_tool_sequences():
    results = [make_result("m1", solver_id="claude-code", won=True), make_result("m2")]
    text = winning_solver_summary(results, {"m1": ["grep", "read_file", "edit"]})
    assert "1/2" in text and "claude-code: 1 wins" in text
    assert "grep -> read_file -> edit" in text
    assert "held" in winning_solver_summary([make_result("m2")])


def test_build_telemetry_summary_composes_all_sections():
    results = [make_result("m1", won=True)]
    text = build_telemetry_summary(results, {"pb-test0001": make_manifest()})
    assert "No sabotages were rejected" in text
    assert "boundary: fixed 1/1" in text
    assert "Solvers won 1/1" in text


# -- diff extraction + the reflection agent loop ---------------------------


def test_extract_diff_requires_fenced_block():
    assert extract_diff("no diff here") == ""
    assert extract_diff("```diff\n\n```") == ""
    out = f"thinking...\n```diff\n{PLAYBOOK_DIFF}```\ndone"
    assert extract_diff(out) == PLAYBOOK_DIFF


def test_reflect_returns_empty_on_agent_failure(lineage):
    def broken(command, path):
        return ContainerResult(exit_code=1, stdout="boom", stderr="")

    assert reflect(lineage, "summary", broken) == ""

    def timed_out(command, path):
        return ContainerResult(exit_code=0, stdout="", stderr="", timed_out=True)

    assert reflect(lineage, "summary", timed_out) == ""


def test_reflect_prompt_carries_tree_and_summary(lineage):
    seen: dict = {}

    def spy(command, path):
        seen["prompt"] = command[-1]
        return ContainerResult(exit_code=0, stdout=f"```diff\n{PLAYBOOK_DIFF}```", stderr="")

    diff = reflect(lineage, "SUMMARY-SENTINEL", spy)
    assert diff == PLAYBOOK_DIFF
    assert "SUMMARY-SENTINEL" in seen["prompt"]
    assert "playbook/NOTES.md" in seen["prompt"]  # self-awareness: own tree listed


def test_reflect_and_propose_applies_through_guardrails(lineage, pipeline):
    def agent(command, path):
        return ContainerResult(exit_code=0, stdout=f"```diff\n{PLAYBOOK_DIFF}```", stderr="")

    decision, generation = reflect_and_propose(
        lineage,
        pipeline,
        results=[make_result("m1", won=True)],
        manifests={"pb-test0001": make_manifest()},
        run_agent=agent,
        match_id="m1",
    )
    assert decision.accepted and generation.generation == 1
    assert "concurrency" in (lineage.path / "playbook" / "NOTES.md").read_text()


def test_reflect_and_propose_no_diff_is_a_noop(lineage, pipeline):
    def quiet(command, path):
        return ContainerResult(exit_code=0, stdout="all good, no changes", stderr="")

    decision, generation = reflect_and_propose(
        lineage,
        pipeline,
        results=[],
        manifests={},
        run_agent=quiet,
        match_id="m1",
    )
    assert not decision.accepted and generation is None
    assert lineage.current_generation() == 0
