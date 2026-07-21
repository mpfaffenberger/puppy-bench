"""Continuous repo prospecting: maintain a vetted candidate pool 24/7.

Batch-time discovery finds out a repo is unusable AFTER paying snapshot +
env build + baseline for it (yield problem, observed in production: 0/8).
The prospector inverts that: a background loop discovers repos, mines
their PRs, and DEEP-VETS them - actually building the env image and
running the clean-tree suite - so `run_batch` samples only from repos
proven to produce runnable instances.

Vetting costs no LLM tokens (docker compute only), so it can grind
around the clock. The loop also ingests finished batch states, feeding
real outcomes (certified instances, env failures) back into repo quality
records - the benchmark learns where the good hunting grounds are.

DB is a JSON file under ``settings.data_dir/prospector/repos.json``:
harness-side operational state, not benchmark provenance.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pydantic import BaseModel, Field

from puppy_bench.config import settings
from puppy_bench.models import CandidatePR

#: (candidate) -> (baseline_ok, fail_reason, test_count). Injectable.
VerifyFn = Callable[[CandidatePR], tuple[bool, str, int]]


def _utcnow() -> datetime:
    return datetime.now(UTC)


class RepoRecord(BaseModel):
    repo: str
    stars: int = 0
    candidates_seen: int = 0
    last_mined: datetime | None = None
    last_verified: datetime | None = None
    baseline_ok: bool | None = None  # None = never verified
    baseline_tests: int = 0
    fail_reason: str = ""
    # experience from real batches (ingested):
    instances_certified: int = 0
    instances_failed: int = 0


class ProspectorDB(BaseModel):
    repos: dict[str, RepoRecord] = Field(default_factory=dict)
    updated_at: datetime = Field(default_factory=_utcnow)

    # -- persistence -------------------------------------------------------

    @staticmethod
    def path() -> Path:
        d = settings.data_dir / "prospector"
        d.mkdir(parents=True, exist_ok=True)
        return d / "repos.json"

    @classmethod
    def load(cls) -> ProspectorDB:
        path = cls.path()
        if path.exists():
            return cls.model_validate_json(path.read_text())
        return cls()

    def save(self) -> None:
        self.updated_at = _utcnow()
        self.path().write_text(self.model_dump_json(indent=2))

    # -- record access -----------------------------------------------------

    def record(self, repo: str) -> RepoRecord:
        return self.repos.setdefault(repo, RepoRecord(repo=repo))

    def vetted_repos(self, *, ttl_days: int = 14, now: datetime | None = None) -> list[str]:
        """Repos verified runnable recently, best experience first."""
        now = now or _utcnow()
        cutoff = now - timedelta(days=ttl_days)
        good = [
            r for r in self.repos.values()
            if r.baseline_ok
            and r.last_verified is not None
            and r.last_verified >= cutoff
        ]
        good.sort(
            key=lambda r: (r.instances_certified, r.candidates_seen, r.repo),
            reverse=True,
        )
        return [r.repo for r in good]

    def verification_targets(
        self, *, ttl_days: int = 14, now: datetime | None = None
    ) -> list[str]:
        """Repos worth (re)verifying: have candidates, never checked or
        stale. Never-checked first - exploration beats re-confirmation."""
        now = now or _utcnow()
        cutoff = now - timedelta(days=ttl_days)
        due = [
            r for r in self.repos.values()
            if r.candidates_seen > 0
            and (r.last_verified is None or r.last_verified < cutoff)
        ]
        due.sort(key=lambda r: (r.last_verified is not None, r.repo))
        return [r.repo for r in due]


# -- deep verification ------------------------------------------------------


def verify_candidate(candidate: CandidatePR) -> tuple[bool, str, int]:
    """The real (docker-heavy) vet: snapshot -> env image -> one baseline
    suite run. Workspace is deleted afterwards; only the verdict is kept.
    Flake quarantine happens properly at batch time - one run is enough to
    answer 'can this repo produce instances at all?'."""
    from puppy_bench.sandbox.docker_env import build_image
    from puppy_bench.sandbox.test_runner import (
        baseline_is_usable,
        discover_test_command,
        snapshot_flake_check,
    )
    from puppy_bench.sourcing.snapshot import SnapshotBuilder

    task = SnapshotBuilder().build(candidate)
    workspace = Path(task.workspace_path)
    try:
        image = build_image(workspace)
        command = discover_test_command(workspace)
        quarantined, baseline = snapshot_flake_check(image, workspace, command, runs=1)
        ok = baseline_is_usable(baseline, quarantined)
        reason = "" if ok else "; ".join(
            r.message or r.test_id for r in baseline.records if not r.passed
        )[:300]
        return ok, reason, len(baseline.records)
    except Exception as exc:  # noqa: BLE001 - verdicts, not crashes
        return False, f"{type(exc).__name__}: {exc}"[:300], 0
    finally:
        shutil.rmtree(workspace, ignore_errors=True)


# -- batch-experience ingestion ---------------------------------------------


def ingest_batch_states(db: ProspectorDB, batches_dir: Path | None = None) -> int:
    """Fold finished batch outcomes into repo records. Real experience
    outranks synthetic vetting: a repo that certifies instances is gold;
    one that fails builds in production gets demoted regardless of vet."""
    from puppy_bench.orchestration import BatchState

    batches_dir = batches_dir or settings.data_dir / "batches"
    if not batches_dir.is_dir():
        return 0
    ingested = 0
    for state_file in sorted(batches_dir.glob("*/state.json")):
        try:
            state = BatchState.model_validate_json(state_file.read_text())
        except ValueError:
            continue
        for plan in state.plans:
            rec = db.record(plan.candidate.repo)
            if plan.status == "ready" and not plan.control:
                rec.instances_certified += 1
            elif plan.status == "failed":
                rec.instances_failed += 1
                if "clean-tree suite fails" in plan.error:
                    rec.baseline_ok = False
                    rec.fail_reason = plan.error[:300]
        ingested += 1
    return ingested


# -- one prospecting cycle ---------------------------------------------------


def run_cycle(
    db: ProspectorDB,
    *,
    discover: Callable[[], list[str]],
    mine: Callable[[str], list[CandidatePR]],
    verify: VerifyFn = verify_candidate,
    verify_budget: int = 5,
    log: Callable[[str], None] = print,
) -> None:
    """discover -> mine -> vet (budgeted) -> save. All phases injectable."""
    for repo in discover():
        rec = db.record(repo)
        try:
            candidates = mine(repo)
        except Exception as exc:  # noqa: BLE001
            log(f"[mine] {repo}: ERROR {exc}")
            continue
        rec.candidates_seen = len(candidates)
        rec.last_mined = _utcnow()
        if candidates:
            rec.stars = candidates[0].stars
        db.save()

    ingest_batch_states(db)
    db.save()

    targets = db.verification_targets()[:verify_budget]
    log(f"[vet] {len(targets)} repo(s) due for verification")
    for repo in targets:
        rec = db.record(repo)
        candidates = mine(repo)
        if not candidates:
            continue
        newest = max(candidates, key=lambda c: c.merged_at)
        log(f"[vet] {repo}: building + baselining PR #{newest.pr_number}...")
        ok, reason, tests = verify(newest)
        rec.last_verified = _utcnow()
        rec.baseline_ok = ok
        rec.baseline_tests = tests
        rec.fail_reason = reason
        db.save()
        log(f"[vet] {repo}: {'OK (%d tests)' % tests if ok else 'REJECTED: ' + reason[:120]}")
