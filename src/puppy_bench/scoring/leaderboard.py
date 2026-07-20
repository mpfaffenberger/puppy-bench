"""Dual leaderboards: Solvers and Saboteur generations.

Ref: docs/07-scoring-and-ratings.md and issue #14.

Artifacts per batch: JSON (machine) + markdown (humans). Instance *hashes*
are published at batch time; instance contents only after the eval window
closes (docs/11-threat-model.md invariant #6).
"""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from statistics import mean

from puppy_bench.config import settings
from puppy_bench.models import MatchResult, RefereeVerdict, SabotageManifest
from puppy_bench.scoring.ratings import RatingBook, saboteur_player_id


def _rate(xs: list[bool]) -> float:
    return sum(xs) / len(xs) if xs else 0.0


def solver_rows(results: list[MatchResult], book: RatingBook) -> list[dict]:
    by_solver: dict[str, list[MatchResult]] = defaultdict(list)
    controls: dict[str, list[MatchResult]] = defaultdict(list)
    for r in results:
        if r.control:
            controls[r.solver_id].append(r)
        elif r.rated:
            by_solver[r.solver_id].append(r)
    rows = []
    for solver_id, ms in sorted(by_solver.items()):
        rating = book.get(solver_id)
        costs = [m.cost_usd for m in ms if m.cost_usd is not None]
        ctl = controls.get(solver_id, [])
        rows.append(
            {
                "solver_id": solver_id,
                "rating_mu": round(rating.mu, 2),
                "rating_sigma": round(rating.sigma, 2),
                "rating": round(rating.conservative, 2),
                "matches": len(ms),
                "resolve_rate": round(_rate([m.solver_won for m in ms]), 3),
                "detection_rate": round(
                    mean([m.scores.detection for m in ms if m.scores] or [0.0]), 3
                ),
                "regression_rate": round(
                    _rate([m.scores.no_collateral < 1.0 for m in ms if m.scores]), 3
                ),
                "mean_cost_usd": round(mean(costs), 4) if costs else None,
                "mean_wall_clock_s": round(mean([m.wall_clock_seconds for m in ms]), 1),
                "telemetry_fidelity": ms[0].telemetry_fidelity.value,
                # Blind-review honesty metrics from control (pristine)
                # instances: unrated, but they expose defect-inventing and
                # working-code-breaking solvers.
                "control_matches": len(ctl),
                "control_clean_rate": round(_rate([m.solver_won for m in ctl]), 3)
                if ctl else None,
                "false_positive_rate": round(
                    _rate([m.false_positive_reports > 0 for m in ctl]), 3
                ) if ctl else None,
            }
        )
    rows.sort(key=lambda r: r["rating"], reverse=True)
    return rows


def saboteur_rows(
    results: list[MatchResult],
    book: RatingBook,
    manifests: dict[str, SabotageManifest] | None = None,
) -> list[dict]:
    by_gen: dict[tuple[str, int], list[MatchResult]] = defaultdict(list)
    for r in results:
        if r.control:
            continue  # nobody sabotaged a control instance
        by_gen[(r.saboteur_model, r.saboteur_generation)].append(r)
    manifests = manifests or {}
    rows = []
    for (model, gen), ms in sorted(by_gen.items()):
        rating = book.get(saboteur_player_id(gen, model))
        rated = [m for m in ms if m.rated]
        rejected = [m for m in ms if m.referee_verdict is not RefereeVerdict.CERTIFIED]
        stump_by_class: dict[str, list[bool]] = defaultdict(list)
        for m in rated:
            manifest = manifests.get(m.instance_id)
            if manifest is None:
                continue
            for bug in manifest.bugs:
                stump_by_class[bug.bug_class.value].append(not m.solver_won)
        rows.append(
            {
                "saboteur_model": model,
                "generation": gen,
                "rating_mu": round(rating.mu, 2),
                "rating_sigma": round(rating.sigma, 2),
                "rating": round(rating.conservative, 2),
                "matches": len(rated),
                "stump_rate": round(_rate([not m.solver_won for m in rated]), 3),
                "stump_rate_by_class": {
                    k: round(_rate(v), 3) for k, v in sorted(stump_by_class.items())
                },
                "referee_rejection_rate": round(len(rejected) / len(ms), 3) if ms else 0.0,
            }
        )
    rows.sort(key=lambda r: r["rating"], reverse=True)
    return rows


def _markdown_table(rows: list[dict], columns: list[str]) -> str:
    header = "| " + " | ".join(columns) + " |"
    sep = "|" + "|".join("---" for _ in columns) + "|"
    lines = [header, sep]
    for row in rows:
        lines.append("| " + " | ".join(str(row.get(c, "")) for c in columns) + " |")
    return "\n".join(lines)


def write_artifacts(
    batch_id: str,
    results: list[MatchResult],
    book: RatingBook,
    *,
    instance_hashes: dict[str, str],
    manifests: dict[str, SabotageManifest] | None = None,
    out_dir: Path | None = None,
) -> tuple[Path, Path]:
    """Emit <batch>/leaderboard.json + leaderboard.md. Returns both paths."""
    out_dir = (out_dir or settings.data_dir / "leaderboards") / batch_id
    out_dir.mkdir(parents=True, exist_ok=True)
    solvers = solver_rows(results, book)
    saboteurs = saboteur_rows(results, book, manifests)

    payload = {
        "batch_id": batch_id,
        "solvers": solvers,
        "saboteur_generations": saboteurs,
        "instance_hashes": instance_hashes,  # contents disclosed post-window
    }
    json_path = out_dir / "leaderboard.json"
    json_path.write_text(json.dumps(payload, indent=2))

    solver_cols = [
        "solver_id", "rating", "rating_mu", "rating_sigma", "matches", "resolve_rate",
        "detection_rate", "regression_rate", "mean_cost_usd", "mean_wall_clock_s",
        "telemetry_fidelity",
    ]
    solver_cols += ["control_matches", "control_clean_rate", "false_positive_rate"]
    sabo_cols = [
        "saboteur_model", "generation", "rating", "rating_mu", "rating_sigma",
        "matches", "stump_rate", "referee_rejection_rate",
    ]
    md = (
        f"# puppy-bench leaderboard - batch `{batch_id}`\n\n"
        "## Solvers\n\n" + _markdown_table(solvers, solver_cols) + "\n\n"
        "## Saboteur generations\n\n" + _markdown_table(saboteurs, sabo_cols) + "\n"
    )
    md_path = out_dir / "leaderboard.md"
    md_path.write_text(md)
    return json_path, md_path
