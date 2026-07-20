"""Tests for the prospector pool (sourcing/prospector.py). All fakes."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import make_candidate

from puppy_bench.config import settings
from puppy_bench.orchestration import BatchSpec, BatchState, InstancePlan
from puppy_bench.sourcing.prospector import (
    ProspectorDB,
    ingest_batch_states,
    run_cycle,
)

NOW = datetime(2026, 7, 20, tzinfo=UTC)


@pytest.fixture(autouse=True)
def scratch_data_dir(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path)


def quiet(_: str) -> None:
    pass


def test_db_roundtrip():
    db = ProspectorDB()
    db.record("o/a").baseline_ok = True
    db.save()
    assert ProspectorDB.load().repos["o/a"].baseline_ok is True


def test_vetted_requires_ok_and_freshness():
    db = ProspectorDB()
    fresh = db.record("o/fresh")
    fresh.baseline_ok, fresh.last_verified = True, NOW - timedelta(days=2)
    stale = db.record("o/stale")
    stale.baseline_ok, stale.last_verified = True, NOW - timedelta(days=40)
    bad = db.record("o/bad")
    bad.baseline_ok, bad.last_verified = False, NOW
    assert db.vetted_repos(now=NOW) == ["o/fresh"]


def test_vetted_ranks_battle_tested_repos_first():
    db = ProspectorDB()
    for name, certified in (("o/rookie", 0), ("o/veteran", 5)):
        r = db.record(name)
        r.baseline_ok, r.last_verified = True, NOW
        r.instances_certified = certified
    assert db.vetted_repos(now=NOW)[0] == "o/veteran"


def test_verification_targets_prefer_never_checked():
    db = ProspectorDB()
    never = db.record("o/never")
    never.candidates_seen = 3
    stale = db.record("o/stale")
    stale.candidates_seen = 2
    stale.baseline_ok, stale.last_verified = True, NOW - timedelta(days=30)
    no_candidates = db.record("o/empty")
    no_candidates.candidates_seen = 0
    targets = db.verification_targets(now=NOW)
    assert targets == ["o/never", "o/stale"]


def test_cycle_mines_vets_within_budget_and_persists():
    db = ProspectorDB()
    vetted_calls = []

    def verify(candidate):
        vetted_calls.append(candidate.repo)
        return True, "", 42

    run_cycle(
        db,
        discover=lambda: ["o/a", "o/b", "o/c"],
        mine=lambda repo: [make_candidate(repo=repo)],
        verify=verify,
        verify_budget=2,
        log=quiet,
    )
    assert len(vetted_calls) == 2  # budget respected
    reloaded = ProspectorDB.load()
    assert reloaded.repos["o/a"].baseline_ok is True
    assert reloaded.repos["o/a"].baseline_tests == 42
    assert reloaded.repos["o/c"].baseline_ok is None  # out of budget, still tracked


def test_cycle_survives_mining_errors():
    db = ProspectorDB()

    def mine(repo):
        if repo == "o/broken":
            raise RuntimeError("rate limited")
        return [make_candidate(repo=repo)]

    run_cycle(db, discover=lambda: ["o/broken", "o/fine"], mine=mine,
              verify=lambda c: (True, "", 1), verify_budget=1, log=quiet)
    assert "o/fine" in db.repos


def test_ingest_batch_states_feeds_experience_back():
    spec = BatchSpec(batch_id="b1", seed=1, n_instances=2,
                     saboteur_models=["m"], solver_ids=["s"])
    plans = [
        InstancePlan(candidate=make_candidate(repo="o/good"), control=False,
                     saboteur_model="m", status="ready"),
        InstancePlan(candidate=make_candidate(repo="o/crusty"), control=False,
                     saboteur_model="m", status="failed",
                     error="RuntimeError: clean-tree suite fails: ['suite::exit']"),
    ]
    state = BatchState(spec=spec, plans=plans)
    batch_dir = settings.data_dir / "batches" / "b1"
    batch_dir.mkdir(parents=True)
    (batch_dir / "state.json").write_text(state.model_dump_json())

    db = ProspectorDB()
    assert ingest_batch_states(db) == 1
    assert db.repos["o/good"].instances_certified == 1
    assert db.repos["o/crusty"].baseline_ok is False  # demoted by experience
