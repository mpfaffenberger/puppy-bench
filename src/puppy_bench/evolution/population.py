"""Saboteur population pool with tournament selection.

Ref: docs/08-self-modification.md and issue #23 (stretch).

Instead of a single lineage tip, maintain a pool of N generations (each is
already an independently rated player and a git tag - lineage.checkout gives
us any variant for free). Which generation sabotages the next instance is
picked by k-way tournament: sample k pool members, play the best-rated.
Budget remains the selection pressure; chronically low-rated variants fall
out of the pool. Runs at Nx compute cost only when the pool is actually
exercised - pool size 1 degrades to the single-lineage behavior.
"""

from __future__ import annotations

import random

from puppy_bench.scoring.ratings import RatingBook, saboteur_player_id


class PopulationPool:
    """Pure selection logic over the shared rating book. Checkout/execution
    stays the orchestrator's job (lineage.checkout(generation))."""

    def __init__(self, book: RatingBook, *, size: int = 4):
        if size < 1:
            raise ValueError("pool size must be >= 1")
        self.book = book
        self.size = size

    def active_pool(self, all_generations: list[int]) -> list[int]:
        """Top-rated ``size`` generations by conservative rating. The newest
        generation always stays in (it needs matches to earn a rating)."""
        if not all_generations:
            return []
        newest = max(all_generations)
        ranked = sorted(
            all_generations,
            key=lambda g: self.book.get(saboteur_player_id(g)).conservative,
            reverse=True,
        )
        pool = ranked[: self.size]
        if newest not in pool:
            pool[-1] = newest
        return sorted(pool)

    def tournament_select(
        self, all_generations: list[int], *, k: int = 2, rng: random.Random | None = None
    ) -> int:
        """k-way tournament over the active pool: sample k, return the one
        with the best conservative rating."""
        pool = self.active_pool(all_generations)
        if not pool:
            raise ValueError("no generations to select from")
        rng = rng or random.Random()
        contenders = rng.sample(pool, min(k, len(pool)))
        return max(
            contenders,
            key=lambda g: self.book.get(saboteur_player_id(g)).conservative,
        )
