"""Batch orchestration: the loop that turns library pieces into a benchmark.

Ref: docs/07-scoring-and-ratings.md (matchmaking design) and the session
decisions layered on top of it:

- **Shared seeded batch.** Every solver faces the identical instance set
  (``sample_batch``), so within-batch comparisons are paired (McNemar).
- **Cert-once-solve-many.** Sabotage is certified once per instance; every
  solver then plays the same sabotaged tree. The solve executor owns
  copying the variant so solvers never contaminate each other.
- **Control instances.** A seeded fraction of instances stay pristine.
  Controls are unrated but expose defect-inventing solvers
  (false-positive rate) under the blind review framing.
- **Role-swap ready.** Each instance is assigned one saboteur model
  (deterministic round-robin); saboteur players are rated per
  ``(model, generation)`` so asymmetric model pairs accumulate ratings.
- **Resumable.** State is persisted after every transition; re-running a
  crashed batch skips completed work. Real matches cost real dollars.

The orchestrator owns sequencing, state, pairing, and ratings. The three
executors (build / certify / solve) own everything container-shaped and are
injectable, so the whole state machine is unit-testable without Docker or
LLMs - the same pattern as SaboteurDriver.run_agent and SolverRunner.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, Field

from puppy_bench.config import settings
from puppy_bench.models import (
    CandidatePR,
    MatchResult,
    SabotageManifest,
    SolverConfig,
    TaskInstance,
)
from puppy_bench.scoring.leaderboard import write_artifacts
from puppy_bench.scoring.ratings import RatingBook, mcnemar_p, paired_outcomes
from puppy_bench.sourcing.miner import sample_batch

Log = Callable[[str], None]


# -- plan / state ----------------------------------------------------------


class BatchSpec(BaseModel):
    """Immutable description of a batch. Recorded so the batch is
    reproducible and auditable (seed included)."""

    batch_id: str
    seed: int
    n_instances: int
    control_rate: float = 0.2
    saboteur_models: list[str]
    solver_ids: list[str]
    generation: int = 0


class InstancePlan(BaseModel):
    """One instance's lifecycle. ``status`` transitions:

    pending -> built -> ready (certified sabotage, or control)
                     -> rejected (referee refused every attempt)
    any     -> failed (infrastructure error; never blocks the batch)
    """

    candidate: CandidatePR
    control: bool
    saboteur_model: str = ""
    status: str = "pending"
    task: TaskInstance | None = None
    manifest: SabotageManifest | None = None
    error: str = ""

    @property
    def key(self) -> str:
        return f"{self.candidate.repo}#{self.candidate.pr_number}"


class BatchState(BaseModel):
    spec: BatchSpec
    plans: list[InstancePlan] = Field(default_factory=list)
    results: list[MatchResult] = Field(default_factory=list)

    @property
    def done_match_ids(self) -> set[str]:
        return {r.match_id for r in self.results}


# -- executors (the injectable, container-shaped part) ---------------------


@dataclass
class CertOutcome:
    certified: bool
    manifest: SabotageManifest | None = None
    verdict: str = ""


@dataclass
class Executors:
    """Phase implementations supplied by the caller (scripts/run_batch.py
    wires the real Docker/LLM ones; tests wire fakes).

    - ``build_instance``: snapshot + env image + flake baseline + humanized
      prompt; returns a fully populated TaskInstance.
    - ``certify``: run the saboteur retry loop for one model against the
      task workspace. On success the workspace IS the sabotaged tree; on
      failure it must be restored pristine.
    - ``solve``: run one solver against a fresh copy of the (sabotaged or
      pristine) tree, score it, and return a complete MatchResult.
    """

    build_instance: Callable[[CandidatePR], TaskInstance]
    certify: Callable[[TaskInstance, str], CertOutcome]
    solve: Callable[[TaskInstance, SolverConfig, SabotageManifest | None, bool], MatchResult]


# -- planning --------------------------------------------------------------


def plan_batch(spec: BatchSpec, candidates: list[CandidatePR]) -> BatchState:
    """Deterministic batch plan: seeded sample, seeded control flips,
    round-robin saboteur assignment. Same spec + candidates -> same plan."""
    sampled = sample_batch(candidates, spec.n_instances, spec.seed)
    rng = random.Random(spec.seed)
    plans: list[InstancePlan] = []
    sabo_i = 0
    for candidate in sampled:
        control = rng.random() < spec.control_rate
        model = ""
        if not control and spec.saboteur_models:
            model = spec.saboteur_models[sabo_i % len(spec.saboteur_models)]
            sabo_i += 1
        plans.append(
            InstancePlan(candidate=candidate, control=control, saboteur_model=model)
        )
    return BatchState(spec=spec, plans=plans)


# -- persistence -----------------------------------------------------------


def batch_dir(batch_id: str) -> Path:
    d = settings.data_dir / "batches" / batch_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def save_state(state: BatchState) -> Path:
    path = batch_dir(state.spec.batch_id) / "state.json"
    path.write_text(state.model_dump_json(indent=2))
    return path


def load_state(batch_id: str) -> BatchState | None:
    path = batch_dir(batch_id) / "state.json"
    if not path.exists():
        return None
    return BatchState.model_validate_json(path.read_text())


# -- execution -------------------------------------------------------------


def _advance_instance(
    plan: InstancePlan, executors: Executors, log: Log
) -> None:
    """Drive one plan to 'ready'/'rejected' (or 'failed'). Idempotent per
    status: resuming re-enters exactly where the plan left off."""
    if plan.status == "pending":
        log(f"[{plan.key}] building instance...")
        plan.task = executors.build_instance(plan.candidate)
        plan.status = "built"
    if plan.status == "built":
        if plan.control:
            log(f"[{plan.key}] control instance (pristine)")
            plan.status = "ready"
        else:
            log(f"[{plan.key}] certifying sabotage ({plan.saboteur_model})...")
            outcome = executors.certify(plan.task, plan.saboteur_model)
            if outcome.certified:
                plan.manifest = outcome.manifest
                plan.status = "ready"
            else:
                plan.status = "rejected"
                plan.error = outcome.verdict
            log(f"[{plan.key}] {plan.status}")


def match_id_for(instance_id: str, solver_id: str) -> str:
    return f"m-{instance_id}--{solver_id}"


def run_batch(
    state: BatchState,
    executors: Executors,
    solvers: list[SolverConfig],
    book: RatingBook,
    *,
    log: Log = print,
) -> BatchState:
    """Execute (or resume) a batch. State is saved after every transition;
    instance failures are recorded and skipped, never fatal."""
    for plan in state.plans:
        if plan.status in ("rejected", "failed"):
            continue
        try:
            _advance_instance(plan, executors, log)
        except Exception as exc:  # noqa: BLE001 - one instance != the batch
            plan.status = "failed"
            plan.error = f"{type(exc).__name__}: {exc}"
            log(f"[{plan.key}] FAILED: {plan.error}")
        save_state(state)
        if plan.status != "ready":
            continue

        for solver in solvers:
            mid = match_id_for(plan.task.instance_id, solver.id)
            if mid in state.done_match_ids:
                continue
            log(f"[{plan.key}] solving with {solver.id}...")
            try:
                result = executors.solve(
                    plan.task, solver, plan.manifest, plan.control
                )
            except Exception as exc:  # noqa: BLE001
                log(f"[{plan.key}] solve FAILED ({solver.id}): {exc}")
                continue
            result.match_id = mid
            result.batch_id = state.spec.batch_id
            result.saboteur_model = plan.saboteur_model
            result.saboteur_generation = state.spec.generation
            result.control = plan.control
            if result.rated and not plan.control:
                book.rate_match(result)
                book.save()
            state.results.append(result)
            save_state(state)
            log(f"[{plan.key}] {solver.id}: "
                f"{'control' if plan.control else 'match'} "
                f"solver_won={result.solver_won}")
    return state


# -- finalization ----------------------------------------------------------


def paired_stats(
    results: list[MatchResult], solver_ids: Iterable[str]
) -> list[dict]:
    """McNemar discordant-pair tests for every solver pair over shared
    rated instances. The honest 'is A better than B?' answer."""
    ids = sorted(set(solver_ids))
    rated = [r for r in results if r.rated and not r.control]
    rows = []
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            wins_a, wins_b = paired_outcomes(rated, a, b)
            rows.append(
                {
                    "solver_a": a,
                    "solver_b": b,
                    "a_won_b_lost": wins_a,
                    "b_won_a_lost": wins_b,
                    "mcnemar_p": round(mcnemar_p(wins_a, wins_b), 4),
                }
            )
    return rows


def finalize_batch(state: BatchState, book: RatingBook) -> dict[str, Path]:
    """Leaderboard + paired-stats artifacts for a (possibly partial) batch."""
    import json

    manifests = {
        p.task.instance_id: p.manifest
        for p in state.plans
        if p.task is not None and p.manifest is not None
    }
    hashes = {
        p.task.instance_id: p.task.provenance_hash
        for p in state.plans
        if p.task is not None
    }
    json_path, md_path = write_artifacts(
        state.spec.batch_id,
        state.results,
        book,
        instance_hashes=hashes,
        manifests=manifests,
    )
    paired = paired_stats(state.results, state.spec.solver_ids)
    paired_path = json_path.parent / "paired.json"
    paired_path.write_text(json.dumps(paired, indent=2))
    return {"leaderboard": json_path, "markdown": md_path, "paired": paired_path}
