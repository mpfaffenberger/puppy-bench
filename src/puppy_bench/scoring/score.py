"""Component scoring engine.

Ref: docs/07-scoring-and-ratings.md and issue #13.

All functions here are pure - the orchestrator feeds in suite results and
diffs; nothing here touches Docker or the network. Weights live in
configs/scoring.toml, not in code.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

from puppy_bench.config import settings
from puppy_bench.models import ComponentScores, DefectReport, SabotageManifest
from puppy_bench.sandbox.test_runner import SuiteResult


@dataclass(frozen=True)
class ScoringPolicy:
    weights: dict[str, float]
    precision_grace_ratio: float
    precision_decay_span: float

    @classmethod
    def load(cls, path: Path | None = None) -> ScoringPolicy:
        path = path or settings.configs_dir / "scoring.toml"
        raw = tomllib.loads(path.read_text())
        return cls(
            weights=raw["weights"],
            precision_grace_ratio=raw["precision"]["grace_ratio"],
            precision_decay_span=raw["precision"]["decay_span"],
        )


def _clamp01(x: float) -> float:
    return max(0.0, min(1.0, x))


# -- detection (0.2): REPORT.json overlap with manifest -------------------

def _hunks_overlap(a_start: int, a_end: int, b_start: int | None, b_end: int | None) -> bool:
    if b_start is None:
        return False
    b_end = b_end if b_end is not None else b_start
    return a_start <= b_end and b_start <= a_end


def detection_score(reports: list[DefectReport], manifest: SabotageManifest) -> float:
    """Per bug: 0.5 credit for naming the file, another 0.5 for hitting the
    hunk. Averaged over all injected bugs."""
    if not manifest.bugs:
        return 0.0
    total = 0.0
    for bug in manifest.bugs:
        file_hits = [r for r in reports if r.file == bug.file]
        if not file_hits:
            continue
        total += 0.5
        if any(
            _hunks_overlap(bug.hunk.start, bug.hunk.end, r.line_start, r.line_end)
            for r in file_hits
        ):
            total += 0.5
    return total / len(manifest.bugs)


# -- repair (0.5): hidden oracle tests on the final tree ------------------

def repair_score(oracle_result: SuiteResult) -> float:
    """Fraction of oracle tests passing. Empty oracle suite scores 0 - a
    certified sabotage always has at least one oracle (gate check #2)."""
    if not oracle_result.records:
        return 0.0
    return len(oracle_result.passed_ids) / len(oracle_result.records)


# -- no collateral damage (0.2): upstream suite post-fix ------------------

def no_collateral_score(upstream: SuiteResult, quarantined: set[str] | frozenset[str]) -> float:
    """Fraction of non-quarantined upstream tests passing post-fix."""
    considered = [r for r in upstream.records if r.test_id not in quarantined]
    if not considered:
        return 0.0
    passed = sum(1 for r in considered if r.passed)
    return passed / len(considered)


# -- precision (0.1): churn penalty ---------------------------------------

def precision_score(
    churn_lines: int, needed_lines: int, policy: ScoringPolicy
) -> float:
    """1.0 while churn stays within grace of the manifest's hunk span, then a
    linear decay. Guards against shotgun rewrites."""
    if churn_lines <= 0:
        return 1.0
    need = max(needed_lines, 1)
    allowed = policy.precision_grace_ratio * need
    if churn_lines <= allowed:
        return 1.0
    overflow = (churn_lines - allowed) / (policy.precision_decay_span * need)
    return _clamp01(1.0 - overflow)


def manifest_needed_lines(manifest: SabotageManifest) -> int:
    return sum(b.hunk.end - b.hunk.start + 1 for b in manifest.bugs)


# -- assembly -------------------------------------------------------------

def score_match(
    *,
    reports: list[DefectReport],
    manifest: SabotageManifest,
    oracle_result: SuiteResult,
    upstream_result: SuiteResult,
    quarantined: set[str] | frozenset[str],
    churn_lines: int,
    policy: ScoringPolicy | None = None,
) -> tuple[ComponentScores, bool]:
    """Return component scores and the rating outcome.

    Solver *wins* iff every oracle test passes AND the non-quarantined
    upstream suite has no regressions. Partial component credit is retained
    for leaderboards regardless of the binary outcome.
    """
    policy = policy or ScoringPolicy.load()
    repair = repair_score(oracle_result)
    collateral = no_collateral_score(upstream_result, quarantined)
    scores = ComponentScores(
        detection=detection_score(reports, manifest),
        repair=repair,
        no_collateral=collateral,
        precision=precision_score(churn_lines, manifest_needed_lines(manifest), policy),
    )
    solver_won = (
        bool(oracle_result.records)
        and repair == 1.0
        and upstream_result.all_passing(quarantined)
    )
    return scores, solver_won
