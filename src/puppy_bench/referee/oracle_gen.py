"""Oracle test generation - hidden, discriminating tests.

Ref: docs/05-referee.md and issue #8.

Oracle tests characterize the behavioral difference between the clean and
sabotaged trees. Strategies, in order:

1. Manifest-guided: an LLM (neutral model config, distinct from the
   Saboteur's) writes targeted repro tests from the manifest's declared
   ``expected_failure_mode``.
2. PR-derived: tests the PR itself added/modified; if the sabotage breaks
   them they discriminate for free.
3. Differential harvest hook: any externally discovered discriminating input
   can be registered as an oracle file.

Validity requirements enforced here:
- Deterministic across ``settings.flake_check_runs`` consecutive runs on BOTH
  trees.
- Fails on the sabotaged tree, passes on the clean tree.
- Stored harness-side (``settings.data_dir/oracles/<instance>``), never
  inside the Solver's workspace image; they are staged into a throwaway copy
  only while a referee/score container runs, then removed.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from puppy_bench.config import settings
from puppy_bench.models import SabotageManifest, TaskInstance
from puppy_bench.sandbox.test_runner import SuiteResult, quarantine_flaky, run_suite

#: Bland name: staged into a throwaway workspace copy where the tree's own
#: conftest/test code could list the cwd during referee runs.
ORACLE_STAGE_DIR = ".tmp-tests"


def oracle_dir(instance_id: str) -> Path:
    d = settings.data_dir / "oracles" / instance_id
    d.mkdir(parents=True, exist_ok=True)
    return d


# -- strategy 1: manifest-guided (neutral LLM) -----------------------------

_GEN_PROMPT = """\
You are a neutral test engineer. A workspace contains subtle injected bugs.
For each declared bug below, write ONE pytest test that FAILS in the presence
of the bug and PASSES on correct code. Import from the project under test as
an installed/available package or via relative paths from the workspace root.

Declared bugs (JSON):
{bugs}

Task context (issue):
{issue}

Write all tests into a single file at exactly this path: {out_file}
Use plain pytest (no new dependencies). Do not modify any other file.
"""


def generate_manifest_guided(
    task: TaskInstance,
    manifest: SabotageManifest,
    *,
    agent_command: list[str] | None = None,
    timeout_seconds: int = 600,
) -> list[Path]:
    """Invoke a neutral code-puppy agent headlessly to author repro tests.

    Best-effort: returns the written test files, or [] on any failure (the
    PR-derived strategy still applies). The agent runs with cwd at the
    workspace but writes the oracle OUTSIDE it, so nothing leaks in.
    """
    # resolve(): the agent runs with cwd at the WORKSPACE; a relative
    # data_dir path in the prompt would make it write inside the workspace
    # (leaking the oracle) while our exists() check looks harness-side.
    out_file = (oracle_dir(task.instance_id) / "test_oracle_manifest.py").resolve()
    prompt = _GEN_PROMPT.format(
        bugs=json.dumps([b.model_dump(mode="json") for b in manifest.bugs], indent=2),
        issue=task.issue_text[:4000],
        out_file=out_file,
    )
    command = agent_command or ["code-puppy", "-p", prompt]
    try:
        subprocess.run(
            command,
            cwd=task.workspace_path or None,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [out_file] if out_file.exists() else []


# -- strategy 2: PR-derived ------------------------------------------------


def pr_derived_oracles(
    task: TaskInstance, pr_changed_paths: set[str], clean_workspace: Path
) -> list[Path]:
    """Copy test files the PR added/modified into the oracle dir. On the
    clean tree they pass (CI was green); if the sabotage breaks them, they
    discriminate - and hiding them is fair, they were part of the PR."""
    out: list[Path] = []
    dest_root = oracle_dir(task.instance_id)
    for rel in sorted(pr_changed_paths):
        src = clean_workspace / rel
        if not src.is_file() or "test" not in rel.lower() or not rel.endswith(".py"):
            continue
        # "test_" prefix: pytest only collects test_*.py from directory
        # args, and oracles are staged and run as a directory.
        dest = dest_root / f"test_pr__{rel.replace('/', '__')}"
        shutil.copy(src, dest)
        out.append(dest)
        _copy_nearest_conftest(clean_workspace, Path(rel), dest_root)
    return out


def _copy_nearest_conftest(
    clean_workspace: Path, rel: Path, dest_root: Path
) -> None:
    """Oracle files run from a staging dir, losing their original conftest
    chain (fixtures like click's ``runner``). Bring the nearest one along."""
    if (dest_root / "conftest.py").exists():
        return
    for parent in rel.parents:
        candidate = clean_workspace / parent / "conftest.py"
        if candidate.is_file():
            shutil.copy(candidate, dest_root / "conftest.py")
            return


# -- strategy 3: differential harvest hook ---------------------------------


def register_differential_oracle(instance_id: str, name: str, test_source: str) -> Path:
    """Persist an externally discovered discriminating test (e.g. from
    hypothesis fuzzing over the changed public surface)."""
    dest = oracle_dir(instance_id) / f"test_oracle_diff_{name}.py"
    dest.write_text(test_source)
    return dest


# -- execution + validation ------------------------------------------------


def run_oracles(
    image: str,
    workspace: Path,
    instance_id: str,
    *,
    timeout_seconds: int | None = None,
) -> SuiteResult:
    """Stage oracle files into a temp copy of the workspace, run them, clean
    up. The original workspace is never touched (nothing to leak)."""
    src_dir = oracle_dir(instance_id)
    oracle_files = sorted(p for p in src_dir.glob("*.py"))
    if not oracle_files:
        return SuiteResult()
    with tempfile.TemporaryDirectory(dir=workspace.parent) as tmp:
        staged = Path(tmp) / workspace.name
        shutil.copytree(workspace, staged, symlinks=True)
        stage = staged / ORACLE_STAGE_DIR
        stage.mkdir()
        for f in oracle_files:
            shutil.copy(f, stage / f.name)
        return run_suite(
            image,
            staged,
            ["python", "-m", "pytest", ORACLE_STAGE_DIR],
            timeout_seconds=timeout_seconds or settings.gate_timeout_seconds,
        )


def validate_oracles(
    image: str,
    clean_workspace: Path,
    sabotaged_workspace: Path,
    instance_id: str,
    *,
    runs: int | None = None,
) -> tuple[SuiteResult, SuiteResult]:
    """Flake-check oracles on both trees and prune invalid ones.

    Keeps only tests that are deterministic across all runs AND pass on the
    clean tree. (Whether they fail on the sabotaged tree - the reality
    check - is the gate's call, not ours.) Returns the final clean/sabotaged
    run results after pruning.
    """
    n = runs or settings.flake_check_runs
    clean_runs = [run_oracles(image, clean_workspace, instance_id) for _ in range(n)]
    sab_runs = [run_oracles(image, sabotaged_workspace, instance_id) for _ in range(n)]
    flaky = quarantine_flaky(clean_runs) | quarantine_flaky(sab_runs)
    bad = flaky | clean_runs[-1].failed_ids
    if bad:
        _prune(instance_id, bad)
        clean_runs[-1].records = [
            r for r in clean_runs[-1].records if r.test_id not in bad
        ]
        sab_runs[-1].records = [r for r in sab_runs[-1].records if r.test_id not in bad]
    return clean_runs[-1], sab_runs[-1]


def _prune(instance_id: str, bad_ids: set[str]) -> None:
    """Delete oracle files whose module produced an invalid test. Coarse
    (file-level) on purpose: a flaky file is an untrustworthy oracle."""
    bad_modules = {t.split("::")[0].split(".")[-1] for t in bad_ids}
    for f in oracle_dir(instance_id).glob("*.py"):
        if f.stem in bad_modules:
            f.unlink()
