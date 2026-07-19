"""Ledger invariants: append-only, atomic overdraft rejection (issue #20 <- #16)."""

import pytest
from pydantic import ValidationError

from puppy_bench.evolution.ledger import (
    BudgetLedger,
    OverdraftError,
    credit_for_loss,
    margin_from_medians,
)


def make_ledger(tmp_path) -> BudgetLedger:
    return BudgetLedger(tmp_path / "ledger.jsonl")


def test_credit_debit_balance(tmp_path):
    ledger = make_ledger(tmp_path)
    ledger.credit(300, match_id="m1", generation=0)
    ledger.debit(100, match_id="m2", generation=1)
    assert ledger.balance() == 200


def test_overdraft_rejected_atomically(tmp_path):
    ledger = make_ledger(tmp_path)
    ledger.credit(50, match_id="m1", generation=0)
    before = ledger.path.read_text()
    with pytest.raises(OverdraftError):
        ledger.debit(51, match_id="m2", generation=1)
    assert ledger.path.read_text() == before  # nothing persisted
    assert ledger.balance() == 50


def test_zero_or_negative_amounts_rejected(tmp_path):
    ledger = make_ledger(tmp_path)
    with pytest.raises(ValueError):
        ledger.credit(0, match_id="m", generation=0)
    with pytest.raises(ValueError):
        ledger.debit(-5, match_id="m", generation=0)


def test_append_only_no_mutable_access(tmp_path):
    ledger = make_ledger(tmp_path)
    entry = ledger.credit(10, match_id="m1", generation=0)
    assert isinstance(ledger.entries, tuple)  # no list handle escapes
    with pytest.raises(ValidationError):  # frozen pydantic model
        entry.chars = 9999


def test_persistence_survives_reload(tmp_path):
    make_ledger(tmp_path).credit(120, match_id="m1", generation=0)
    reloaded = make_ledger(tmp_path)
    assert reloaded.balance() == 120
    assert reloaded.entries[0].match_id == "m1"
    assert reloaded.entries[0].seq == 0


def test_margin_formula_anchors():
    neutral = margin_from_medians(
        cost_usd=None, wall_clock_seconds=None,
        median_cost_usd=None, median_wall_clock_seconds=None,
    )
    assert neutral == 0.5
    free_win = margin_from_medians(
        cost_usd=0.0, wall_clock_seconds=0.0,
        median_cost_usd=1.0, median_wall_clock_seconds=100.0,
    )
    assert free_win == 1.0
    median_win = margin_from_medians(
        cost_usd=1.0, wall_clock_seconds=100.0,
        median_cost_usd=1.0, median_wall_clock_seconds=100.0,
    )
    assert median_win == 0.5
    struggled = margin_from_medians(
        cost_usd=5.0, wall_clock_seconds=1000.0,
        median_cost_usd=1.0, median_wall_clock_seconds=100.0,
    )
    assert struggled == 0.0


def test_credit_for_loss_scales_with_margin():
    assert credit_for_loss(0.0, base_chars=200) == 100
    assert credit_for_loss(0.5, base_chars=200) == 150
    assert credit_for_loss(1.0, base_chars=200) == 200


def test_credit_solver_win_writes_reasoned_entry(tmp_path):
    ledger = make_ledger(tmp_path)
    entry = ledger.credit_solver_win(match_id="m9", generation=2, margin=1.0)
    assert entry.chars == 200
    assert "margin=1.000" in entry.reason
