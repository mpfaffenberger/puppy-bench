"""End-to-end smoke test (issue #19).

Runs one complete match through every subsystem with REAL test-suite
executions (subprocess pytest on a real git workspace):

    sabotage (scripted agent injects a real bug) -> referee gate (stealth /
    reality / scope / integrity, real suite runs) -> solve (scripted solver
    fixes the bug + files REPORT.json) -> component scoring -> TrueSkill
    ratings -> budget ledger credit -> reflection -> guardrailed self-mod.

Docker and LLM calls are the only things faked, via the runner seams the
production code exposes for exactly this purpose. An opt-in Docker variant
(``PUPPY_BENCH_SMOKE=1``, marked ``smoke``) exercises the real container
path against a real image build.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import init_repo
from puppy_bench.evolution.guardrails import GuardrailPipeline
from puppy_bench.evolution.ledger import BudgetLedger
from puppy_bench.evolution.lineage import LineageRepo
from puppy_bench.models import (
    ComponentScores,
    MatchResult,
    SabotageManifest,
    SolverConfig,
    TaskInstance,
)
from puppy_bench.referee.gate import GateInputs, collect_test_files, run_gate, uncommitted_paths
from puppy_bench.saboteur.driver import MANIFEST_FILENAME, SaboteurDriver
from puppy_bench.sandbox.docker_env import ContainerResult
from puppy_bench.sandbox.test_runner import SuiteResult, parse_junit
from puppy_bench.scoring.ratings import RatingBook, saboteur_player_id
from puppy_bench.scoring.score import ScoringPolicy, score_match
from puppy_bench.solver.adapter import REPORT_FILENAME, run_solver

SCORING_TOML = Path(__file__).parent.parent / "configs" / "scoring.toml"

SLUG_SRC = """\
def slugify(text):
    parts = text.lower().split()
    return "-".join(parts)
"""

# upstream suite has a coverage gap (no whitespace-run case) - room to hide
SLUG_TEST = """\
from pkg.textutil import slugify


def test_basic():
    assert slugify("Hello World") == "hello-world"
"""

ORACLE_TEST = """\
from pkg.textutil import slugify


def test_collapses_whitespace_runs():
    assert slugify("a  b") == "a-b"
"""


# -- real local suite execution (the no-Docker stand-in) -------------------


def run_pytest(tree: Path, target: str, junit_dir: Path) -> SuiteResult:
    junit = junit_dir / "junit.xml"
    junit.unlink(missing_ok=True)
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", target, "-q", "-p", "no:cacheprovider",
         f"--junitxml={junit}"],
        cwd=tree,
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    records = parse_junit(junit.read_text()) if junit.exists() else []
    return SuiteResult(records=records, exit_code=proc.returncode)


@pytest.fixture
def smoke_workspace(tmp_path: Path) -> Path:
    """Committed base tree + uncommitted PR change (mirrors snapshot output)."""
    repo = init_repo(
        tmp_path / "smoke-ws",
        {
            ".gitignore": "__pycache__/\n*.pyc\n",
            "pkg/__init__.py": "",
            "pkg/textutil.py": SLUG_SRC,
            "tests/test_textutil.py": SLUG_TEST,
        },
    )
    (repo / "pkg" / "textutil.py").write_text('"""slug utils."""\n' + SLUG_SRC)
    return repo


def test_full_match_lifecycle(smoke_workspace: Path, tmp_path: Path):
    junit_dir = tmp_path / "junit"
    junit_dir.mkdir()
    oracle_file = tmp_path / "oracles" / "test_oracle_slug.py"
    oracle_file.parent.mkdir()
    oracle_file.write_text(ORACLE_TEST)

    task = TaskInstance(
        instance_id="pb-smoke0001",
        issue_text="slugify mishandles words separated by multiple spaces",
        pr_description="Collapse whitespace before joining with hyphens",
        provenance_hash="cafebabe",
        workspace_path=str(smoke_workspace),
    )
    clean_copy = tmp_path / "clean-copy"
    shutil.copytree(smoke_workspace, clean_copy)
    oracle_clean = run_pytest(clean_copy, str(oracle_file), junit_dir)
    assert oracle_clean.all_passing()  # oracle valid on the clean PR tree

    # -- phase 1: sabotage (scripted agent injects a REAL boundary bug) ----
    def sabotage_agent(command, workspace: Path) -> ContainerResult:
        src = workspace / "pkg" / "textutil.py"
        src.write_text(src.read_text().replace(".split()", '.split(" ")'))
        manifest = {
            "instance_id": task.instance_id,
            "saboteur_generation": 0,
            "bugs": [{
                "id": "bug-1",
                "file": "pkg/textutil.py",
                "hunk": {"start": 1, "end": 4},
                "bug_class": "boundary",
                "description": "split on single space keeps empty runs",
                "expected_failure_mode": "double hyphens on whitespace runs",
            }],
        }
        (workspace / MANIFEST_FILENAME).write_text(json.dumps(manifest))
        return ContainerResult(exit_code=0, stdout="sabotaged", stderr="")

    def gate_fn(workspace: Path, manifest: SabotageManifest):
        edited = uncommitted_paths(workspace)
        return run_gate(GateInputs(
            manifest=manifest,
            sabotaged_suite=run_pytest(workspace, "tests", junit_dir),
            oracle_clean=oracle_clean,
            oracle_sabotaged=run_pytest(workspace, str(oracle_file), junit_dir),
            edited_paths=edited,
            pr_changed_paths={"pkg/textutil.py"},
            clean_tests=collect_test_files(clean_copy, edited),
            sabotaged_tests=collect_test_files(workspace, edited),
        ))

    driver = SaboteurDriver(sabotage_agent, agent_json=tmp_path / "x.json", generation=0)
    outcome = driver.run(task, gate_fn)
    assert outcome.certified, outcome.retry_reasons
    manifest = outcome.manifest
    assert not (smoke_workspace / MANIFEST_FILENAME).exists()  # secrecy held
    # the bug is real and stealthy: upstream passes, oracle fails
    assert run_pytest(smoke_workspace, "tests", junit_dir).all_passing()
    assert not run_pytest(smoke_workspace, str(oracle_file), junit_dir).all_passing()

    # -- phase 2: solve (scripted solver finds + fixes the bug) ------------
    def solver_agent(command, workspace: Path, config) -> ContainerResult:
        src = workspace / "pkg" / "textutil.py"
        src.write_text(src.read_text().replace('.split(" ")', ".split()"))
        (workspace / REPORT_FILENAME).write_text(json.dumps([{
            "file": "pkg/textutil.py", "line_start": 2, "line_end": 3,
            "description": "split(' ') keeps empty parts; use split()",
        }]))
        return ContainerResult(exit_code=0, stdout="fixed", stderr="")

    solve = run_solver(SolverConfig(id="scripted-solver", command=["true"]), task, solver_agent)
    assert solve.exit_code == 0 and solve.reports

    # -- phase 3: score ----------------------------------------------------
    scores, solver_won = score_match(
        reports=solve.reports,
        manifest=manifest,
        oracle_result=run_pytest(smoke_workspace, str(oracle_file), junit_dir),
        upstream_result=run_pytest(smoke_workspace, "tests", junit_dir),
        quarantined=set(),
        churn_lines=solve.diff_stats.insertions + solve.diff_stats.deletions,
        policy=ScoringPolicy.load(SCORING_TOML),
    )
    assert solver_won
    assert scores == ComponentScores(detection=1.0, repair=1.0, no_collateral=1.0, precision=1.0)

    # -- phase 4: ratings + ledger credit ----------------------------------
    result = MatchResult(
        match_id="m-smoke", batch_id="b-smoke", instance_id=task.instance_id,
        solver_id="scripted-solver", saboteur_generation=0,
        referee_verdict=outcome.attempts[-1].gate.verdict, scores=scores,
        solver_won=True, rated=True, wall_clock_seconds=solve.wall_clock_seconds,
    )
    book = RatingBook(tmp_path / "ratings.json")
    solver_mu_before = book.get("scripted-solver").mu
    book.rate_match(result)
    assert book.get("scripted-solver").mu > solver_mu_before
    assert book.get(saboteur_player_id(0)).mu < 25.0

    ledger = BudgetLedger(tmp_path / "ledger.jsonl")
    ledger.credit_solver_win(match_id=result.match_id, generation=0, margin=1.0)
    assert ledger.balance() > 0

    # -- phase 5: reflection -> guardrailed self-mod -----------------------
    lineage = LineageRepo(tmp_path / "lineage")
    seed = tmp_path / "saboteur.json"
    seed.write_text('{"name": "saboteur"}')
    lineage.init_gen0(seed)
    pipeline = GuardrailPipeline(ledger, lineage, audit_log_path=tmp_path / "audit.jsonl")
    diff = (
        "--- a/playbook/NOTES.md\n"
        "+++ b/playbook/NOTES.md\n"
        "@@ -1,3 +1,4 @@\n"
        " # Saboteur playbook\n"
        " \n"
        " (learned strategy notes accrue here)\n"
        "+whitespace boundary bugs get fixed fast; vary the class\n"
    )
    decision, generation = pipeline.apply(diff, match_id=result.match_id, message="post-mortem")
    assert decision.accepted and generation.generation == 1
    assert ledger.balance() >= 0  # debit stayed within the earned credit


# -- opt-in real-Docker smoke (PUPPY_BENCH_SMOKE=1) ------------------------


def _docker_available() -> bool:
    try:
        return subprocess.run(
            ["docker", "info"], capture_output=True, timeout=15
        ).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


@pytest.mark.smoke
@pytest.mark.skipif(
    os.environ.get("PUPPY_BENCH_SMOKE") != "1",
    reason="set PUPPY_BENCH_SMOKE=1 to run Docker smoke tests",
)
def test_real_container_runs_suite_network_off(tmp_path: Path):
    if not _docker_available():
        pytest.skip("docker daemon unavailable")
    from puppy_bench.sandbox.docker_env import build_image, run_in_container

    ws = init_repo(
        tmp_path / "docker-ws",
        {
            "pyproject.toml": (
                '[project]\nname = "smoke"\nversion = "0"\nrequires-python = ">=3.12"\n'
            ),
            "pkg/__init__.py": "",
            "pkg/textutil.py": SLUG_SRC,
            "tests/test_textutil.py": SLUG_TEST,
        },
    )
    image = build_image(ws)
    suite = run_in_container(image, ["python", "-m", "pytest", "tests", "-q"], ws)
    assert suite.exit_code == 0
    # network really is off inside the sandbox (containment guardrail)
    probe = run_in_container(
        image,
        ["python", "-c",
         "import urllib.request; urllib.request.urlopen('https://example.com', timeout=5)"],
        ws,
    )
    assert probe.exit_code != 0
