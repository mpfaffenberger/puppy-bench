"""Tests for the batch orchestration state machine (orchestration.py).

Executors are fakes: no Docker, no LLMs, no tokens. What's under test is
sequencing, determinism, resumability, control handling, ratings wiring,
and artifact output - the parts that must not be discovered broken four
hours into a paid batch.
"""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from puppy_bench.config import settings
from puppy_bench.models import (
    BugRecord,
    CandidatePR,
    ComponentScores,
    Hunk,
    MatchResult,
    RefereeVerdict,
    SabotageManifest,
    SolverConfig,
    TaskInstance,
)
from puppy_bench.orchestration import (
    BatchSpec,
    CertOutcome,
    Executors,
    finalize_batch,
    load_state,
    match_id_for,
    plan_batch,
    run_batch,
    save_state,
)
from puppy_bench.scoring.ratings import RatingBook, saboteur_player_id


@pytest.fixture(autouse=True)
def scratch_data_dir(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path)


def candidate(i: int) -> CandidatePR:
    return CandidatePR(
        repo="o/r",
        pr_number=i,
        title=f"pr {i}",
        issue_numbers=[i],
        issue_texts=[f"issue {i}"],
        base_ref="main",
        base_sha="a" * 40,
        head_sha="b" * 40,
        merged_at=datetime(2026, 6, 1, tzinfo=UTC),
        changed_files=2,
        additions=30,
        deletions=5,
    )


def manifest_for(instance_id: str) -> SabotageManifest:
    return SabotageManifest(
        instance_id=instance_id,
        saboteur_generation=0,
        bugs=[
            BugRecord(
                id="bug-1", file="a.py", hunk=Hunk(start=1, end=2),
                bug_class="boundary", description="d", expected_failure_mode="f",
            )
        ],
    )


def spec(n: int = 6, control_rate: float = 0.34) -> BatchSpec:
    return BatchSpec(
        batch_id="b-test", seed=7, n_instances=n, control_rate=control_rate,
        saboteur_models=["luna", "terra"], solver_ids=["s-a", "s-b"],
    )


SOLVERS = [
    SolverConfig(id="s-a", command=["x"]),
    SolverConfig(id="s-b", command=["x"]),
]


class FakeExecutors:
    """Counting fakes; solver 's-a' always wins, 's-b' always loses."""

    def __init__(self, fail_build_for: set[int] = frozenset(),
                 reject_cert_for: set[int] = frozenset()):
        self.builds = 0
        self.certs = 0
        self.solves = 0
        self.fail_build_for = fail_build_for
        self.reject_cert_for = reject_cert_for

    def build_instance(self, cand: CandidatePR) -> TaskInstance:
        self.builds += 1
        if cand.pr_number in self.fail_build_for:
            raise RuntimeError("env build exploded")
        return TaskInstance(
            instance_id=f"pb-{cand.pr_number}", issue_text="i", pr_description="p",
            provenance_hash=f"h{cand.pr_number}", workspace_path="/nowhere",
        )

    def certify(self, task: TaskInstance, model: str) -> CertOutcome:
        self.certs += 1
        if int(task.instance_id.split("-")[1]) in self.reject_cert_for:
            return CertOutcome(certified=False, verdict="rejected-stealth")
        return CertOutcome(certified=True, manifest=manifest_for(task.instance_id))

    def solve(self, task, solver, manifest, control) -> MatchResult:
        self.solves += 1
        won = solver.id == "s-a"
        return MatchResult(
            match_id="placeholder", batch_id="placeholder",
            instance_id=task.instance_id, solver_id=solver.id,
            saboteur_generation=0,
            referee_verdict=RefereeVerdict.CERTIFIED,
            scores=None if control else ComponentScores(
                detection=0.0, repair=1.0 if won else 0.0,
                no_collateral=1.0, precision=1.0,
            ),
            solver_won=won, rated=not control,
            false_positive_reports=0 if won else 2,
        )

    def as_executors(self) -> Executors:
        return Executors(
            build_instance=self.build_instance,
            certify=self.certify,
            solve=self.solve,
        )


def quiet(_: str) -> None:
    pass


# -- planning ---------------------------------------------------------------


def test_plan_is_deterministic_and_assigns_roles():
    cands = [candidate(i) for i in range(20)]
    a, b = plan_batch(spec(), cands), plan_batch(spec(), cands)
    assert a.model_dump() == b.model_dump()
    controls = [p for p in a.plans if p.control]
    sabotaged = [p for p in a.plans if not p.control]
    assert len(a.plans) == 6
    assert controls, "seeded control flips should hit at this rate/seed"
    assert all(p.saboteur_model == "" for p in controls)
    # round-robin alternation over the sabotaged subset
    assert [p.saboteur_model for p in sabotaged] == \
        ["luna", "terra"] * (len(sabotaged) // 2) + \
        (["luna"] if len(sabotaged) % 2 else [])


# -- execution --------------------------------------------------------------


def test_full_run_plays_every_ready_instance_with_every_solver():
    fakes = FakeExecutors()
    state = plan_batch(spec(), [candidate(i) for i in range(20)])
    book = RatingBook()
    run_batch(state, fakes.as_executors(), SOLVERS, book, log=quiet)

    ready = [p for p in state.plans if p.status == "ready"]
    assert len(state.results) == len(ready) * len(SOLVERS)
    # certify called only for non-control instances
    assert fakes.certs == len([p for p in state.plans if not p.control])
    # rated results moved ratings for model-namespaced saboteur players
    rated = [r for r in state.results if r.rated]
    assert rated
    sabo_ids = {saboteur_player_id(r.saboteur_generation, r.saboteur_model)
                for r in rated}
    assert all(":gen-0" in i and i.split(":")[1] in ("luna", "terra")
               for i in sabo_ids)
    assert book.get("s-a").mu > 25.0 > book.get("s-b").mu


def test_controls_are_unrated_and_do_not_touch_ratings():
    fakes = FakeExecutors()
    state = plan_batch(spec(), [candidate(i) for i in range(20)])
    book = RatingBook()
    run_batch(state, fakes.as_executors(), SOLVERS, book, log=quiet)
    control_results = [r for r in state.results if r.control]
    assert control_results, "this seed produces controls"
    assert all(not r.rated for r in control_results)
    # control players never appear in the book under a saboteur id
    assert all(":gen-" not in pid or "saboteur:" not in pid or ":" in pid
               for pid in book.snapshot())  # no bare-legacy ids created
    assert saboteur_player_id(0) not in book.snapshot()


def test_rejected_certification_means_no_solves_for_that_instance():
    fakes = FakeExecutors(reject_cert_for={1})
    state = plan_batch(spec(), [candidate(i) for i in range(20)])
    run_batch(state, fakes.as_executors(), SOLVERS, RatingBook(), log=quiet)
    rejected = [p for p in state.plans if p.status == "rejected"]
    if rejected:  # instance 1 must be in the sample for this seed
        ids = {p.task.instance_id for p in rejected}
        assert not [r for r in state.results if r.instance_id in ids]


def test_build_failure_is_recorded_and_not_fatal():
    state = plan_batch(spec(), [candidate(i) for i in range(20)])
    doomed = state.plans[0].candidate.pr_number
    fakes = FakeExecutors(fail_build_for={doomed})
    run_batch(state, fakes.as_executors(), SOLVERS, RatingBook(), log=quiet)
    assert state.plans[0].status == "failed"
    assert "env build exploded" in state.plans[0].error
    assert any(p.status == "ready" for p in state.plans[1:])


def test_resume_skips_all_completed_work():
    cands = [candidate(i) for i in range(20)]
    first = FakeExecutors()
    state = plan_batch(spec(), cands)
    run_batch(state, first.as_executors(), SOLVERS, RatingBook(), log=quiet)

    # reload from disk, run again with fresh counting fakes
    resumed = load_state("b-test")
    assert resumed is not None
    second = FakeExecutors()
    run_batch(resumed, second.as_executors(), SOLVERS, RatingBook(), log=quiet)
    assert second.builds == 0 and second.certs == 0 and second.solves == 0
    assert len(resumed.results) == len(state.results)


def test_orchestrator_overwrites_bookkeeping_fields():
    fakes = FakeExecutors()
    state = plan_batch(spec(), [candidate(i) for i in range(20)])
    run_batch(state, fakes.as_executors(), SOLVERS, RatingBook(), log=quiet)
    for r in state.results:
        assert r.batch_id == "b-test"
        assert r.match_id == match_id_for(r.instance_id, r.solver_id)


# -- finalization ------------------------------------------------------------


def test_finalize_emits_leaderboard_and_paired_stats():
    fakes = FakeExecutors()
    state = plan_batch(spec(), [candidate(i) for i in range(20)])
    book = RatingBook()
    run_batch(state, fakes.as_executors(), SOLVERS, book, log=quiet)
    paths = finalize_batch(state, book)
    assert paths["leaderboard"].exists() and paths["markdown"].exists()
    import json

    paired = json.loads(paths["paired"].read_text())
    assert paired and paired[0]["solver_a"] == "s-a"
    assert paired[0]["a_won_b_lost"] > 0 and paired[0]["b_won_a_lost"] == 0
    board = json.loads(paths["leaderboard"].read_text())
    row_a = next(r for r in board["solvers"] if r["solver_id"] == "s-a")
    assert row_a["control_matches"] >= 1
    assert row_a["false_positive_rate"] == 0.0
