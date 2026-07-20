"""TrueSkill ratings, anchor calibration, paired within-batch stats.

Ref: docs/07-scoring-and-ratings.md and issue #14.

Both Solvers and Saboteur generations are rated players. Saboteur players are
namespaced ``saboteur:gen-N`` so they share the one rating book without id
collisions. Anchor solvers (frozen harness + model) run in every batch; their
performance drift is attributable to task/Saboteur difficulty, not capability.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path

import trueskill

from puppy_bench.config import settings
from puppy_bench.models import MatchResult

_ENV = trueskill.TrueSkill(draw_probability=0.0)


def saboteur_player_id(generation: int, model: str = "") -> str:
    """Rated player id for a saboteur. With role-swapped model pairs each
    saboteur model carries its own lineage and rating; the model-less form
    is the legacy single-lineage namespace."""
    if model:
        return f"saboteur:{model}:gen-{generation}"
    return f"saboteur:gen-{generation}"


@dataclass
class PlayerRating:
    mu: float = _ENV.mu
    sigma: float = _ENV.sigma

    @property
    def conservative(self) -> float:
        """Display rating: mu - 3*sigma (TrueSkill convention)."""
        return self.mu - 3 * self.sigma


class RatingBook:
    """Persistent player_id -> rating map with TrueSkill updates."""

    def __init__(self, path: Path | None = None):
        self.path = path or settings.data_dir / "ratings.json"
        self._ratings: dict[str, PlayerRating] = {}
        if self.path.exists():
            for pid, r in json.loads(self.path.read_text()).items():
                self._ratings[pid] = PlayerRating(**r)

    def get(self, player_id: str) -> PlayerRating:
        return self._ratings.setdefault(player_id, PlayerRating())

    def rate_match(self, result: MatchResult) -> None:
        """Apply one match outcome. Solver vs Saboteur generation, 1v1."""
        solver = self.get(result.solver_id)
        sabo = self.get(
            saboteur_player_id(result.saboteur_generation, result.saboteur_model)
        )
        s_rating = _ENV.create_rating(solver.mu, solver.sigma)
        g_rating = _ENV.create_rating(sabo.mu, sabo.sigma)
        if result.solver_won:
            s_new, g_new = trueskill.rate_1vs1(s_rating, g_rating, env=_ENV)
        else:
            g_new, s_new = trueskill.rate_1vs1(g_rating, s_rating, env=_ENV)
        solver.mu, solver.sigma = s_new.mu, s_new.sigma
        sabo.mu, sabo.sigma = g_new.mu, g_new.sigma

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {pid: {"mu": r.mu, "sigma": r.sigma} for pid, r in self._ratings.items()}
        self.path.write_text(json.dumps(payload, indent=2))

    def snapshot(self) -> dict[str, PlayerRating]:
        return dict(self._ratings)


# -- anchor calibration ---------------------------------------------------

def anchor_win_rate(results: list[MatchResult], anchor_ids: set[str]) -> float | None:
    anchored = [r for r in results if r.solver_id in anchor_ids and r.rated]
    if not anchored:
        return None
    return sum(r.solver_won for r in anchored) / len(anchored)


def anchor_drift(
    batch_results: list[MatchResult],
    historical_win_rate: float | None,
    anchor_ids: set[str],
) -> float | None:
    """Positive drift => batch was *easier* than the historical baseline;
    negative => the Saboteur/tasks got harder. Reported alongside ratings so
    cross-time comparisons stay honest."""
    current = anchor_win_rate(batch_results, anchor_ids)
    if current is None or historical_win_rate is None:
        return None
    return current - historical_win_rate


# -- paired within-batch stats --------------------------------------------

def mcnemar_p(b: int, c: int) -> float:
    """McNemar test p-value (chi-square w/ continuity correction, 1 dof).

    b = instances solver A won and B lost; c = the reverse. Valid because all
    Solvers in a batch face identical seeded instances.
    """
    n = b + c
    if n == 0:
        return 1.0
    chi2 = (abs(b - c) - 1) ** 2 / n
    return math.erfc(math.sqrt(chi2 / 2))


def paired_outcomes(
    results: list[MatchResult], solver_a: str, solver_b: str
) -> tuple[int, int]:
    """Discordant-pair counts (b, c) over shared instances."""
    by_instance: dict[str, dict[str, bool]] = {}
    for r in results:
        if r.solver_id in (solver_a, solver_b) and r.rated:
            by_instance.setdefault(r.instance_id, {})[r.solver_id] = r.solver_won
    b = c = 0
    for outcomes in by_instance.values():
        if len(outcomes) != 2:
            continue
        if outcomes[solver_a] and not outcomes[solver_b]:
            b += 1
        elif outcomes[solver_b] and not outcomes[solver_a]:
            c += 1
    return b, c
