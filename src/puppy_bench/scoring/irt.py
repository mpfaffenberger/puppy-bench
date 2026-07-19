"""Item Response Theory (2PL) scoring layer.

Ref: docs/07-scoring-and-ratings.md and issue #22 (stretch).

Model: P(solver s resolves instance i) = sigmoid(a_i * (theta_s - b_i))
- theta_s: solver ability
- b_i:     instance difficulty
- a_i:     instance discrimination (how sharply it separates abilities)

Fit by joint maximum likelihood via plain gradient ascent with L2 shrinkage
(no scipy needed; deterministic; fine at benchmark scale where the response
matrix is thousands of cells, not millions). Handles changing question
pools the way standardized tests do: abilities stay comparable across
batches because they are estimated jointly with per-instance parameters.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from puppy_bench.models import MatchResult

#: (solver_id, instance_id) -> resolved?
Responses = dict[tuple[str, str], bool]


def responses_from_results(results: list[MatchResult]) -> Responses:
    return {
        (r.solver_id, r.instance_id): r.solver_won for r in results if r.rated
    }


def _sigmoid(x: float) -> float:
    if x >= 0:
        return 1.0 / (1.0 + math.exp(-x))
    e = math.exp(x)
    return e / (1.0 + e)


@dataclass
class Irt2plFit:
    ability: dict[str, float] = field(default_factory=dict)         # theta_s
    difficulty: dict[str, float] = field(default_factory=dict)      # b_i
    discrimination: dict[str, float] = field(default_factory=dict)  # a_i

    def predict(self, solver_id: str, instance_id: str) -> float:
        theta = self.ability.get(solver_id, 0.0)
        b = self.difficulty.get(instance_id, 0.0)
        a = self.discrimination.get(instance_id, 1.0)
        return _sigmoid(a * (theta - b))

    def log_likelihood(self, responses: Responses) -> float:
        total = 0.0
        for (s, i), won in responses.items():
            p = min(max(self.predict(s, i), 1e-9), 1.0 - 1e-9)
            total += math.log(p) if won else math.log(1.0 - p)
        return total


def fit_2pl(
    responses: Responses,
    *,
    iterations: int = 500,
    lr: float = 0.05,
    l2: float = 0.01,
    a_bounds: tuple[float, float] = (0.25, 3.0),
) -> Irt2plFit:
    """Joint MLE gradient ascent. L2 shrinkage anchors the scale (mean
    ability ~ 0) and keeps sparse cells from diverging; discrimination is
    clamped positive so items cannot invert."""
    solvers = sorted({s for s, _ in responses})
    instances = sorted({i for _, i in responses})
    fit = Irt2plFit(
        ability=dict.fromkeys(solvers, 0.0),
        difficulty=dict.fromkeys(instances, 0.0),
        discrimination=dict.fromkeys(instances, 1.0),
    )
    lo, hi = a_bounds
    for _ in range(iterations):
        g_theta = dict.fromkeys(solvers, 0.0)
        g_b = dict.fromkeys(instances, 0.0)
        g_a = dict.fromkeys(instances, 0.0)
        for (s, i), won in responses.items():
            a = fit.discrimination[i]
            spread = fit.ability[s] - fit.difficulty[i]
            err = (1.0 if won else 0.0) - _sigmoid(a * spread)
            g_theta[s] += err * a
            g_b[i] += -err * a
            g_a[i] += err * spread
        for s in solvers:
            fit.ability[s] += lr * (g_theta[s] - l2 * fit.ability[s])
        for i in instances:
            fit.difficulty[i] += lr * (g_b[i] - l2 * fit.difficulty[i])
            a_new = fit.discrimination[i] + lr * (g_a[i] - l2 * (fit.discrimination[i] - 1.0))
            fit.discrimination[i] = min(max(a_new, lo), hi)
    return fit
