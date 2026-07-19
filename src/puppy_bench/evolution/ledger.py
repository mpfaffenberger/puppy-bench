"""Append-only budget ledger, harness-owned.

Ref: docs/08-self-modification.md and issue #16.

Invariants (enforced here, not by trust):
- Append-only: entries are frozen models persisted to an append-only JSONL
  file; no update or delete API exists.
- Atomic overdraft rejection: a debit either fits the current balance or the
  whole operation raises - never partially applied.
- Every entry references the match that caused it (auditable end-to-end).

Credit formula (docs/08): ``credit = base * (0.5 + 0.5 * margin)`` where
margin in [0, 1] derives from the winning Solver's cost/time vs batch
medians - a fast, cheap win means the Saboteur was beaten badly and earns a
bigger learning budget.
"""

from __future__ import annotations

import json
from pathlib import Path

from puppy_bench.config import settings
from puppy_bench.models import Ledger, LedgerEntry, LedgerEntryKind


class OverdraftError(RuntimeError):
    """Debit exceeds balance - rejected atomically."""


def _clamp01(x: float) -> float:
    return max(0.0, min(1.0, x))


def margin_from_medians(
    *,
    cost_usd: float | None,
    wall_clock_seconds: float | None,
    median_cost_usd: float | None,
    median_wall_clock_seconds: float | None,
) -> float:
    """Margin of defeat in [0, 1].

    Per available dimension: ratio r = solver value / batch median; margin
    component = 1 - r/2 clamped to [0, 1]. r=0 (instant, free win) -> 1;
    r=1 (median win) -> 0.5; r>=2 (struggled) -> 0. Dimensions with no data
    are skipped; no data at all yields the neutral 0.5.
    """
    components: list[float] = []
    for value, median in (
        (cost_usd, median_cost_usd),
        (wall_clock_seconds, median_wall_clock_seconds),
    ):
        if value is None or median is None or median <= 0:
            continue
        components.append(_clamp01(1.0 - (value / median) / 2.0))
    if not components:
        return 0.5
    return sum(components) / len(components)


def credit_for_loss(margin: float, base_chars: int | None = None) -> int:
    base = base_chars if base_chars is not None else settings.base_credit_chars
    return round(base * (0.5 + 0.5 * _clamp01(margin)))


class BudgetLedger:
    """JSONL-backed, append-only. The Saboteur never holds a write handle."""

    def __init__(self, path: Path | None = None):
        self.path = path or settings.data_dir / "ledger.jsonl"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._ledger = Ledger()
        if self.path.exists():
            for line in self.path.read_text().splitlines():
                if line.strip():
                    self._ledger.entries.append(LedgerEntry.model_validate_json(line))

    @property
    def entries(self) -> tuple[LedgerEntry, ...]:
        return tuple(self._ledger.entries)  # no mutable access

    def balance(self) -> int:
        return self._ledger.balance()

    def _append(self, kind: LedgerEntryKind, chars: int, match_id: str,
                generation: int, reason: str) -> LedgerEntry:
        entry = LedgerEntry(
            seq=len(self._ledger.entries),
            kind=kind,
            chars=chars,
            match_id=match_id,
            generation=generation,
            reason=reason,
        )
        # persist first, then update memory - a crash mid-write is re-read on
        # next load; memory never claims an entry the file lacks.
        with self.path.open("a") as f:
            f.write(entry.model_dump_json() + "\n")
        self._ledger.entries.append(entry)
        return entry

    def credit(self, chars: int, *, match_id: str, generation: int,
               reason: str = "solver win") -> LedgerEntry:
        if chars <= 0:
            raise ValueError("credit must be positive")
        return self._append(LedgerEntryKind.CREDIT, chars, match_id, generation, reason)

    def debit(self, chars: int, *, match_id: str, generation: int,
              reason: str = "self-mod applied") -> LedgerEntry:
        """Atomic: balance is checked and the entry written under the same
        call; overdraft raises before anything is persisted."""
        if chars <= 0:
            raise ValueError("debit must be positive")
        balance = self.balance()
        if chars > balance:
            raise OverdraftError(f"debit {chars} exceeds balance {balance}")
        return self._append(LedgerEntryKind.DEBIT, chars, match_id, generation, reason)

    def credit_solver_win(
        self,
        *,
        match_id: str,
        generation: int,
        margin: float,
    ) -> LedgerEntry:
        chars = credit_for_loss(margin)
        return self.credit(
            chars,
            match_id=match_id,
            generation=generation,
            reason=f"solver win, margin={margin:.3f}",
        )

    def audit_dump(self) -> str:
        return json.dumps(
            [e.model_dump(mode="json") for e in self._ledger.entries], indent=2
        )
