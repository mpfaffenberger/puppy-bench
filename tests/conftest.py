"""Shared fixtures: tiny git workspaces and model factories."""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from puppy_bench.models import (
    BugClass,
    BugRecord,
    CandidatePR,
    ComponentScores,
    Hunk,
    MatchResult,
    RefereeVerdict,
    SabotageManifest,
    TaskInstance,
)


def git(repo: Path, *args: str, input_text: str | None = None) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, input=input_text,
    )
    assert proc.returncode == 0, f"git {args}: {proc.stderr}"
    return proc.stdout


def init_repo(path: Path, files: dict[str, str]) -> Path:
    """Fresh repo with one initial commit of ``files``."""
    path.mkdir(parents=True, exist_ok=True)
    for rel, content in files.items():
        target = path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    git(path, "init", "-q")
    git(path, "config", "user.email", "t@t.invalid")
    git(path, "config", "user.name", "t")
    git(path, "add", "-A")
    git(path, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "initial", "--no-verify")
    return path


CLAMP_SRC = """\
def clamp(x, lo, hi):
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x
"""

CLAMP_TEST = """\
from pkg.core import clamp


def test_low():
    assert clamp(-1, 0, 10) == 0


def test_high():
    assert clamp(11, 0, 10) == 10
"""


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    """Base tree committed; PR change (a docstring tweak) left uncommitted -
    mirrors the snapshot builder's output shape."""
    repo = init_repo(
        tmp_path / "ws",
        {
            "pkg/__init__.py": "",
            "pkg/core.py": CLAMP_SRC,
            "tests/test_core.py": CLAMP_TEST,
        },
    )
    (repo / "pkg" / "core.py").write_text('"""clamp utils."""\n' + CLAMP_SRC)
    return repo


@pytest.fixture
def task(workspace: Path) -> TaskInstance:
    return TaskInstance(
        instance_id="pb-test0001",
        issue_text="clamp() returns wrong bound",
        pr_description="# Fix clamp bounds",
        provenance_hash="deadbeef",
        workspace_path=str(workspace),
    )


def make_manifest(instance_id: str = "pb-test0001", *, generation: int = 0,
                  file: str = "pkg/core.py", bug_class: BugClass = BugClass.BOUNDARY,
                  cosmetic: list[str] | None = None) -> SabotageManifest:
    return SabotageManifest(
        instance_id=instance_id,
        saboteur_generation=generation,
        bugs=[
            BugRecord(
                id="bug-1",
                file=file,
                hunk=Hunk(start=1, end=6),
                bug_class=bug_class,
                description="flipped comparison",
                expected_failure_mode="wrong bound at exact edge",
            )
        ],
        cosmetic_perturbations=cosmetic or [],
    )


def make_result(match_id: str = "m1", *, solver_id: str = "s1",
                instance_id: str = "pb-test0001", generation: int = 0,
                won: bool = False, rated: bool = True,
                verdict: RefereeVerdict = RefereeVerdict.CERTIFIED,
                wall_clock: float = 60.0, cost: float | None = 0.5) -> MatchResult:
    scores = ComponentScores(detection=0.5, repair=1.0 if won else 0.0,
                             no_collateral=1.0, precision=1.0) if rated else None
    return MatchResult(
        match_id=match_id, batch_id="b1", instance_id=instance_id,
        solver_id=solver_id, saboteur_generation=generation,
        referee_verdict=verdict, scores=scores, solver_won=won,
        rated=rated, wall_clock_seconds=wall_clock, cost_usd=cost,
    )


def make_candidate(**overrides) -> CandidatePR:
    defaults = dict(
        repo="octo/demo", pr_number=1, title="fix", body="",
        issue_numbers=[7], issue_texts=["# bug"], base_ref="main",
        base_sha="a" * 40, head_sha="b" * 40,
        merged_at=datetime.now(UTC) - timedelta(days=45),
        changed_files=3, additions=60, deletions=20,
        ci_green=True, has_tests=True, stars=1000,
    )
    defaults.update(overrides)
    return CandidatePR(**defaults)
