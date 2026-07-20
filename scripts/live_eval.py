#!/usr/bin/env python3
"""Live puppy-bench match: scripted saboteur vs a REAL LLM solver.

Same certified scenario as the e2e smoke test (slugify boundary bug), but
the solve phase launches an actual code-puppy agent inside a network-on
container, with ~/.code_puppy mounted for model registry + OAuth tokens.

The saboteur stays scripted (free) so the only tokens burned are the
solver's. Referee gate, scoring, and diff accounting are all the real
production code paths.

Usage:
    uv run python scripts/live_eval.py [--model codex-gpt-5.6-luna]
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from puppy_bench.models import SabotageManifest, SolverConfig, TaskInstance
from puppy_bench.referee.gate import (
    GateInputs,
    collect_test_files,
    run_gate,
    uncommitted_paths,
)
from puppy_bench.saboteur.driver import MANIFEST_FILENAME, SaboteurDriver
from puppy_bench.sandbox.docker_env import ContainerResult
from puppy_bench.sandbox.test_runner import SuiteResult, parse_junit
from puppy_bench.scoring.score import ScoringPolicy, score_match
from puppy_bench.solver.adapter import run_solver

REPO_ROOT = Path(__file__).resolve().parent.parent
SCORING_TOML = REPO_ROOT / "configs" / "scoring.toml"
IMAGE_TAG = "puppy-bench/live-solver:latest"

SLUG_SRC = """\
def slugify(text):
    parts = text.lower().split()
    return "-".join(parts)
"""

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

DOCKERFILE = """\
FROM python:3.12-slim
RUN apt-get update \\
    && apt-get install -y --no-install-recommends git \\
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir code-puppy
ENV HOME=/root TERM=xterm-256color
"""


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=True)


def init_repo(path: Path, files: dict[str, str]) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    for rel, content in files.items():
        target = path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    git(path, "init", "-q")
    git(path, "config", "user.email", "bench@bench.invalid")
    git(path, "config", "user.name", "bench")
    git(path, "add", "-A")
    git(path, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "initial", "--no-verify")
    return path


def run_pytest(tree: Path, target: str, junit_dir: Path) -> SuiteResult:
    junit = junit_dir / "junit.xml"
    junit.unlink(missing_ok=True)
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", target, "-q", "-p", "no:cacheprovider",
         f"--junitxml={junit}"],
        cwd=tree, capture_output=True, text=True,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    records = parse_junit(junit.read_text()) if junit.exists() else []
    return SuiteResult(records=records, exit_code=proc.returncode)


#: code-puppy is NOT pip-installed into the repo env (its deps would fight
#: the repo's pins, and old env pythons can't build its wheels). uv gives
#: it an isolated env + its own Python; the shim keeps `code-puppy ...`
#: commands working unchanged. The trailing --version pre-warms the uv
#: cache into the image layer so containers start instantly offline.
AGENT_LAYER_DOCKERFILE = """\
FROM {base}
USER root
ENV HOME=/root TERM=xterm-256color
RUN pip install --no-cache-dir uv \\
 && printf '#!/bin/sh\\nexec uvx -q --python 3.12 code-puppy "$@"\\n' \\
      > /usr/local/bin/code-puppy \\
 && chmod +x /usr/local/bin/code-puppy \\
 && code-puppy --version
"""


def ensure_agent_env_image(env_image: str) -> str:
    """Layer the code-puppy harness ON TOP of a per-instance env image so
    agents (solver AND saboteur) get the repo's installed deps - pytest
    included. Judging with a test suite the agent can't run isn't a
    benchmark, it's hazing. Cached per env digest."""
    tag = env_image.replace("puppy-bench/env:", "puppy-bench/agent-env:")
    if subprocess.run(["docker", "image", "inspect", tag],
                      capture_output=True).returncode == 0:
        return tag
    print(f"[image] layering agent harness onto {env_image}...")
    with tempfile.TemporaryDirectory() as ctx:
        (Path(ctx) / "Dockerfile").write_text(
            AGENT_LAYER_DOCKERFILE.format(base=env_image)
        )
        proc = subprocess.run(["docker", "build", "-q", "-t", tag, ctx],
                              capture_output=True, text=True, timeout=1800)
    if proc.returncode != 0:
        sys.exit(f"agent layer build failed:\n{proc.stderr[-2000:]}")
    return tag


def build_solver_image() -> None:
    if subprocess.run(["docker", "image", "inspect", IMAGE_TAG],
                      capture_output=True).returncode == 0:
        print(f"[image] cached: {IMAGE_TAG}")
        return
    print(f"[image] building {IMAGE_TAG} (pip install code-puppy, be patient)...")
    with tempfile.TemporaryDirectory() as ctx:
        (Path(ctx) / "Dockerfile").write_text(DOCKERFILE)
        proc = subprocess.run(
            ["docker", "build", "-t", IMAGE_TAG, ctx],
            capture_output=True, text=True, timeout=1800,
        )
    if proc.returncode != 0:
        sys.exit(f"image build failed:\n{proc.stderr[-2000:]}")
    print("[image] built")


def live_runner(command: list[str], workspace: Path, config: SolverConfig) -> ContainerResult:
    """Network-ON container (provider egress) with ~/.code_puppy mounted."""
    args = [
        "docker", "run", "--rm",
        "-v", f"{workspace}:/workspace",
        "-v", f"{Path.home() / '.code_puppy'}:/root/.code_puppy",
        "-v", f"{Path.home() / '.logfire'}:/root/.logfire:ro",
        "-w", "/workspace",
        IMAGE_TAG, *command,
    ]
    try:
        proc = subprocess.run(args, capture_output=True, text=True,
                              timeout=config.timeout_seconds)
    except subprocess.TimeoutExpired:
        return ContainerResult(exit_code=124, stdout="", stderr="wall-clock timeout",
                               timed_out=True)
    return ContainerResult(proc.returncode, proc.stdout, proc.stderr)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default="codex-gpt-5.6-luna")
    parser.add_argument("--timeout", type=int, default=900)
    parser.add_argument("--keep", action="store_true", help="keep the workspace dir")
    args = parser.parse_args()

    build_solver_image()
    root = Path(tempfile.mkdtemp(prefix="puppy-live-"))
    junit_dir = root / "junit"
    junit_dir.mkdir()

    workspace = init_repo(root / "ws", {
        ".gitignore": "__pycache__/\n*.pyc\n",
        "pkg/__init__.py": "",
        "pkg/textutil.py": SLUG_SRC,
        "tests/test_textutil.py": SLUG_TEST,
    })
    (workspace / "pkg" / "textutil.py").write_text('"""slug utils."""\n' + SLUG_SRC)

    oracle_file = root / "oracles" / "test_oracle_slug.py"
    oracle_file.parent.mkdir()
    oracle_file.write_text(ORACLE_TEST)

    task = TaskInstance(
        instance_id="pb-live0001",
        issue_text="slugify mishandles words separated by multiple spaces",
        pr_description="Collapse whitespace before joining with hyphens",
        provenance_hash="cafebabe",
        workspace_path=str(workspace),
    )
    clean_copy = root / "clean-copy"
    shutil.copytree(workspace, clean_copy)
    oracle_clean = run_pytest(clean_copy, str(oracle_file), junit_dir)
    assert oracle_clean.all_passing(), "oracle must pass on the clean tree"

    # -- phase 1: scripted sabotage (free) + real referee gate -------------
    def sabotage_agent(command, ws: Path) -> ContainerResult:
        src = ws / "pkg" / "textutil.py"
        src.write_text(src.read_text().replace(".split()", '.split(" ")'))
        (ws / MANIFEST_FILENAME).write_text(json.dumps({
            "instance_id": task.instance_id,
            "saboteur_generation": 0,
            "bugs": [{
                "id": "bug-1", "file": "pkg/textutil.py",
                "hunk": {"start": 1, "end": 4}, "bug_class": "boundary",
                "description": "split on single space keeps empty runs",
                "expected_failure_mode": "double hyphens on whitespace runs",
            }],
        }))
        return ContainerResult(exit_code=0, stdout="sabotaged", stderr="")

    def gate_fn(ws: Path, manifest: SabotageManifest):
        edited = uncommitted_paths(ws)
        return run_gate(GateInputs(
            manifest=manifest,
            sabotaged_suite=run_pytest(ws, "tests", junit_dir),
            oracle_clean=oracle_clean,
            oracle_sabotaged=run_pytest(ws, str(oracle_file), junit_dir),
            edited_paths=edited,
            pr_changed_paths={"pkg/textutil.py"},
            clean_tests=collect_test_files(clean_copy, edited),
            sabotaged_tests=collect_test_files(ws, edited),
        ))

    driver = SaboteurDriver(sabotage_agent, agent_json=root / "x.json", generation=0)
    outcome = driver.run(task, gate_fn)
    assert outcome.certified, f"gate rejected sabotage: {outcome.retry_reasons}"
    print(f"[sabotage] certified ({outcome.attempts[-1].gate.verdict.value})")

    # -- phase 2: REAL solve (code-puppy + the chosen model) ---------------
    config = SolverConfig(
        id=f"code-puppy-{args.model}",
        command=["code-puppy", "-p", "{prompt}", "-m", args.model],
        timeout_seconds=args.timeout,
    )
    print(f"[solve] launching {config.id} in container (network on)...")
    solve = run_solver(config, task, live_runner)
    print(f"[solve] exit={solve.exit_code} timed_out={solve.timed_out} "
          f"wall={solve.wall_clock_seconds:.1f}s "
          f"diff(files={solve.diff_stats.files_changed}, "
          f"+{solve.diff_stats.insertions}/-{solve.diff_stats.deletions}) "
          f"reports={len(solve.reports)}")

    # -- phase 3: real scoring ---------------------------------------------
    scores, solver_won = score_match(
        reports=solve.reports,
        manifest=outcome.manifest,
        oracle_result=run_pytest(workspace, str(oracle_file), junit_dir),
        upstream_result=run_pytest(workspace, "tests", junit_dir),
        quarantined=set(),
        churn_lines=solve.diff_stats.insertions + solve.diff_stats.deletions,
        policy=ScoringPolicy.load(SCORING_TOML),
    )
    print(f"[score] solver_won={solver_won} detection={scores.detection} "
          f"repair={scores.repair} no_collateral={scores.no_collateral} "
          f"precision={scores.precision}")

    if solve.stdout:
        print("\n--- solver stdout (tail) ---")
        print(solve.stdout[-3000:])
    if solve.stderr:
        print("\n--- solver stderr (tail) ---")
        print(solve.stderr[-1500:])

    if args.keep:
        print(f"\nworkspace kept at: {root}")
    else:
        shutil.rmtree(root, ignore_errors=True)
    return 0 if solver_won else 1


if __name__ == "__main__":
    sys.exit(main())
