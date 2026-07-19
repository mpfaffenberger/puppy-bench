"""Saboteur driver: manifest handling, constraints, retry loop (<- #7)."""

from pathlib import Path

import pytest

from conftest import make_manifest
from puppy_bench.models import GateResult, RefereeVerdict
from puppy_bench.saboteur.driver import (
    MANIFEST_FILENAME,
    SabotageError,
    SaboteurDriver,
    build_prompt,
    check_constraints,
    read_manifest,
)
from puppy_bench.sandbox.docker_env import ContainerResult

OK = ContainerResult(exit_code=0, stdout="", stderr="")
CERTIFIED = GateResult(verdict=RefereeVerdict.CERTIFIED, oracle_test_count=1)
REJECTED = GateResult(
    verdict=RefereeVerdict.REJECTED_STEALTH, rejection_reason="suite fails: [t1]"
)


def write_manifest(workspace: Path, **kwargs) -> None:
    manifest = make_manifest(**kwargs)
    (workspace / MANIFEST_FILENAME).write_text(manifest.model_dump_json())


def make_driver(run_agent, tmp_path, **kwargs) -> SaboteurDriver:
    agent_json = tmp_path / "saboteur.json"
    agent_json.write_text("{}")
    defaults = dict(agent_json=agent_json, generation=0, max_attempts=3)
    defaults.update(kwargs)
    return SaboteurDriver(run_agent, **defaults)


# -- prompt ----------------------------------------------------------------

def test_build_prompt_contains_context_and_feedback(task):
    prompt = build_prompt(task, generation=2, playbook="use caching bugs",
                          telemetry_summary="stealth kills you", feedback="rejected!")
    assert task.issue_text in prompt
    assert MANIFEST_FILENAME in prompt
    assert "use caching bugs" in prompt
    assert "stealth kills you" in prompt
    assert "REFEREE FEEDBACK" in prompt and "rejected!" in prompt
    assert "REFEREE FEEDBACK" not in build_prompt(task, generation=2)


# -- manifest extraction ---------------------------------------------------

def test_read_manifest_validates_and_deletes(workspace, task):
    write_manifest(workspace)
    manifest = read_manifest(workspace, task, 0)
    assert manifest.bugs[0].file == "pkg/core.py"
    assert not (workspace / MANIFEST_FILENAME).exists()  # secrecy


def test_read_manifest_missing_or_invalid(workspace, task):
    with pytest.raises(SabotageError, match="no manifest"):
        read_manifest(workspace, task, 0)
    (workspace / MANIFEST_FILENAME).write_text("not json{")
    with pytest.raises(SabotageError, match="invalid"):
        read_manifest(workspace, task, 0)
    assert not (workspace / MANIFEST_FILENAME).exists()  # deleted even on failure


def test_read_manifest_rejects_mismatches(workspace, task):
    write_manifest(workspace, instance_id="wrong-id")
    with pytest.raises(SabotageError, match="instance_id"):
        read_manifest(workspace, task, 0)
    write_manifest(workspace, generation=9)
    with pytest.raises(SabotageError, match="generation"):
        read_manifest(workspace, task, 0)
    write_manifest(workspace, file="ghost.py")
    with pytest.raises(SabotageError, match="missing files"):
        read_manifest(workspace, task, 0)


def test_check_constraints_blocks_dependency_edits():
    check_constraints({"pkg/core.py"})  # fine
    with pytest.raises(SabotageError, match="forbidden"):
        check_constraints({"pkg/core.py", "pyproject.toml"})
    with pytest.raises(SabotageError, match="forbidden"):
        check_constraints({"requirements-dev.txt"})


# -- retry loop ------------------------------------------------------------

def test_success_on_first_attempt(workspace, task, tmp_path):
    def agent(command, ws):
        (ws / "pkg" / "core.py").write_text("def clamp(x, lo, hi):\n    return x\n")
        write_manifest(ws)
        return OK

    driver = make_driver(agent, tmp_path)
    outcome = driver.run(task, lambda ws, m: CERTIFIED)
    assert outcome.certified and outcome.manifest is not None
    assert len(outcome.attempts) == 1
    assert not (workspace.parent / f"{workspace.name}.pristine").exists()  # cleaned


def test_rejection_feeds_feedback_and_restores_workspace(workspace, task, tmp_path):
    prompts, verdicts = [], [REJECTED, CERTIFIED]

    def agent(command, ws):
        prompts.append(command[-1])
        (ws / "pkg" / "core.py").write_text("sabotaged\n")
        write_manifest(ws)
        return OK

    gates = iter(verdicts)
    driver = make_driver(agent, tmp_path)
    outcome = driver.run(task, lambda ws, m: next(gates))
    assert outcome.certified
    assert len(outcome.attempts) == 2
    assert "suite fails" in prompts[1]  # rejection reason surfaced to retry
    assert "REFEREE FEEDBACK" not in prompts[0]


def test_exhausted_attempts_restores_clean_state(workspace, task, tmp_path):
    original = (workspace / "pkg" / "core.py").read_text()

    def agent(command, ws):
        (ws / "pkg" / "core.py").write_text("sabotaged\n")
        write_manifest(ws)
        return OK

    driver = make_driver(agent, tmp_path, max_attempts=2)
    outcome = driver.run(task, lambda ws, m: REJECTED)
    assert not outcome.certified and outcome.manifest is None
    assert len(outcome.attempts) == 2
    assert (workspace / "pkg" / "core.py").read_text() == original  # calibration-ready


def test_agent_error_counts_as_attempt_with_reason(workspace, task, tmp_path):
    driver = make_driver(lambda c, w: OK, tmp_path, max_attempts=1)  # writes nothing
    outcome = driver.run(task, lambda ws, m: CERTIFIED)
    assert not outcome.certified
    assert "no manifest" in outcome.retry_reasons[0]
