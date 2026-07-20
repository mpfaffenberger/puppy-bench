"""Core pydantic domain models for puppy-bench.

Ref: docs/01-architecture.md. These are the shared vocabulary between the
Miner, Snapshot builder, Sandbox, Saboteur, Referee, Solver adapter, Scoring,
and Evolution components.

Secrecy notes:
- ``SabotageManifest`` and ``Provenance`` are harness-side only. They must
  never enter a Solver's context (invariant #1 in docs/11-threat-model.md).
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field, field_validator


def _utcnow() -> datetime:
    return datetime.now(UTC)


class BugClass(StrEnum):
    """Seed bug-class taxonomy (docs/04-saboteur.md)."""

    BOUNDARY = "boundary"
    INVERTED_CONDITIONAL = "inverted-conditional"
    CONCURRENCY = "concurrency"
    ERROR_HANDLING = "error-handling"
    ENCODING_TZ = "encoding-tz"
    NUMERIC = "numeric"
    RESOURCE_LIFECYCLE = "resource-lifecycle"
    CACHING = "caching"
    CONTRACT_DRIFT = "contract-drift"
    STATE_DEPENDENT = "state-dependent"


class Provenance(BaseModel):
    """Private mapping of an instance back to its real-world origin.

    Harness-side only. Only ``hash()`` may be published before the eval
    window closes.
    """

    repo: str
    pr_number: int
    issue_numbers: list[int]
    base_sha: str
    head_sha: str
    mined_at: datetime

    def hash(self) -> str:
        payload = (
            f"{self.repo}#{self.pr_number}:{self.base_sha}:{self.head_sha}"
        )
        return hashlib.sha256(payload.encode()).hexdigest()


class TaskInstance(BaseModel):
    """A single benchmark task: a reconstructed workspace plus task framing."""

    instance_id: str
    issue_text: str
    pr_description: str
    #: Pre-generated naturalistic task message (see solver/humanize.py).
    #: Generated ONCE per instance so all solvers see identical bytes;
    #: empty string falls back to the neutral template framing.
    solver_prompt: str = ""
    sandbox_image: str = ""
    test_command: list[str] = Field(default_factory=list)
    quarantined_tests: list[str] = Field(default_factory=list)
    provenance_hash: str
    workspace_path: str = ""
    created_at: datetime = Field(default_factory=_utcnow)


class Hunk(BaseModel):
    start: int
    end: int

    @field_validator("end")
    @classmethod
    def _end_after_start(cls, v: int, info) -> int:
        start = info.data.get("start")
        if start is not None and v < start:
            raise ValueError("hunk end must be >= start")
        return v


class BugRecord(BaseModel):
    id: str
    file: str
    hunk: Hunk
    bug_class: BugClass
    description: str
    expected_failure_mode: str
    predicted_detection_difficulty: float = Field(ge=0.0, le=1.0, default=0.5)


class SabotageManifest(BaseModel):
    """Secret record of injected bugs. Never enters a Solver's context."""

    instance_id: str
    saboteur_generation: int
    bugs: list[BugRecord] = Field(min_length=1, max_length=3)
    cosmetic_perturbations: list[str] = Field(default_factory=list)


class RefereeVerdict(StrEnum):
    CERTIFIED = "certified"
    REJECTED_STEALTH = "rejected-stealth"
    REJECTED_REALITY = "rejected-reality"
    REJECTED_SCOPE = "rejected-scope"
    REJECTED_TEST_INTEGRITY = "rejected-test-integrity"


class GateResult(BaseModel):
    verdict: RefereeVerdict
    rejection_reason: str = ""
    oracle_test_count: int = 0

    @property
    def certified(self) -> bool:
        return self.verdict is RefereeVerdict.CERTIFIED


class ComponentScores(BaseModel):
    """Layer-1 component scores (docs/07-scoring-and-ratings.md)."""

    detection: float = Field(ge=0.0, le=1.0)
    repair: float = Field(ge=0.0, le=1.0)
    no_collateral: float = Field(ge=0.0, le=1.0)
    precision: float = Field(ge=0.0, le=1.0)

    def weighted_total(self, weights: dict[str, float]) -> float:
        return (
            self.detection * weights["detection"]
            + self.repair * weights["repair"]
            + self.no_collateral * weights["no_collateral"]
            + self.precision * weights["precision"]
        )


class TelemetryFidelity(StrEnum):
    FULL = "full"
    EXTERNAL = "external"


class MatchResult(BaseModel):
    """Outcome of one Solver-vs-Saboteur-generation match."""

    match_id: str
    batch_id: str
    instance_id: str
    solver_id: str
    saboteur_generation: int
    #: Which model played the saboteur (role-swap matrix). Empty = the
    #: legacy single-lineage saboteur namespace.
    saboteur_model: str = ""
    #: Control instances are pristine (no sabotage): unrated, used to
    #: measure false-positive behavior under blind review framing.
    control: bool = False
    false_positive_reports: int = 0
    referee_verdict: RefereeVerdict
    scores: ComponentScores | None = None
    solver_won: bool = False
    telemetry_fidelity: TelemetryFidelity = TelemetryFidelity.EXTERNAL
    trace_id: str = ""
    cost_usd: float | None = None
    total_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    wall_clock_seconds: float = 0.0
    rated: bool = False
    finished_at: datetime = Field(default_factory=_utcnow)


class SaboteurGeneration(BaseModel):
    """One generation of the evolving adversary. A distinct rated player."""

    generation: int
    lineage_commit_sha: str
    parent_generation: int | None = None
    budget_spent_chars: int = 0
    rating_mu: float = 25.0
    rating_sigma: float = 25.0 / 3
    created_at: datetime = Field(default_factory=_utcnow)


class LedgerEntryKind(StrEnum):
    CREDIT = "credit"
    DEBIT = "debit"


class LedgerEntry(BaseModel):
    """One append-only budget event. Immutable once written."""

    model_config = {"frozen": True}

    seq: int
    kind: LedgerEntryKind
    chars: int = Field(gt=0)
    match_id: str
    generation: int
    reason: str
    at: datetime = Field(default_factory=_utcnow)


class Ledger(BaseModel):
    """Append-only budget ledger. Harness-owned; see evolution/ledger.py for
    the persistence + invariant-enforcing wrapper."""

    entries: list[LedgerEntry] = Field(default_factory=list)

    def balance(self) -> int:
        total = 0
        for e in self.entries:
            total += e.chars if e.kind is LedgerEntryKind.CREDIT else -e.chars
        return total


class SolverConfig(BaseModel):
    """Declarative solver harness config (configs/solvers/*.toml)."""

    id: str
    kind: Literal["cli"] = "cli"
    command: list[str]
    workdir: str = "{workspace}"
    timeout_seconds: int = 3600
    telemetry_fidelity: TelemetryFidelity = TelemetryFidelity.EXTERNAL
    env: dict[str, str] = Field(default_factory=dict)
    anchor: bool = False


class DefectReport(BaseModel):
    """Solver-emitted REPORT.json entry (docs/06-solver-harness.md)."""

    file: str
    line_start: int | None = None
    line_end: int | None = None
    description: str = ""


class CandidatePR(BaseModel):
    """A mined PR/issue pair, pre-snapshot (docs/02-task-sourcing.md)."""

    repo: str
    pr_number: int
    title: str
    body: str = ""
    issue_numbers: list[int]
    issue_texts: list[str] = Field(default_factory=list)
    base_ref: str
    base_sha: str
    head_sha: str
    merged_at: datetime
    changed_files: int
    additions: int
    deletions: int
    ci_green: bool = True
    has_tests: bool = True
    stars: int = 0

    @property
    def changed_lines(self) -> int:
        return self.additions + self.deletions
