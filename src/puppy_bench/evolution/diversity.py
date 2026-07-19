"""Bug-class diversity pressure in the sabotage economy.

Ref: docs/08-self-modification.md and issue #25 (stretch).

Failure mode addressed: degenerate convergence - the Saboteur collapsing
onto one bug class that temporarily stumps Solvers. Counter-pressure: the
budget credit earned per bug class decays exponentially with recent reuse,
so a temporarily-effective class stops paying and exploration resumes.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable

from puppy_bench.models import BugClass, SabotageManifest

#: reuses of a class within the window that halve its credit factor
DEFAULT_HALF_LIFE = 5.0


def class_usage(manifests: Iterable[SabotageManifest]) -> Counter[BugClass]:
    """How often each bug class appeared in the recent manifest window."""
    counts: Counter[BugClass] = Counter()
    for m in manifests:
        for bug in m.bugs:
            counts[bug.bug_class] += 1
    return counts


def diversity_factor(prior_uses: int, half_life: float = DEFAULT_HALF_LIFE) -> float:
    """Multiplier in (0, 1]: 1.0 for a fresh class, halved every
    ``half_life`` prior uses."""
    if prior_uses <= 0:
        return 1.0
    return 0.5 ** (prior_uses / half_life)


def adjusted_credit(
    base_credit: int,
    manifest: SabotageManifest,
    usage: Counter[BugClass],
    *,
    half_life: float = DEFAULT_HALF_LIFE,
) -> int:
    """Scale a match's budget credit by the mean diversity factor of the bug
    classes it used. All-fresh classes keep full credit; grinding one class
    decays toward zero."""
    factors = [
        diversity_factor(usage.get(b.bug_class, 0), half_life) for b in manifest.bugs
    ]
    return round(base_credit * (sum(factors) / len(factors)))
