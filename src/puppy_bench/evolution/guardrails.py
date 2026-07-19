"""Self-modification guardrails - structural, outside the Saboteur's process.

Ref: docs/08-self-modification.md, docs/11-threat-model.md, issue #17.

The Saboteur only *proposes* unified diffs against its lineage repo. The
harness (this module) enforces:

1. Path allowlist - the diff may only touch agents/, playbook/, helpers/
   inside the lineage repo. Referee, scoring, ledger, ratings, sandbox
   policy, and this module are structurally unreachable (they live in a
   different repo the Saboteur has no handle to).
2. Execution containment is the sandbox's job (network-off containers);
   nothing here ever exec()s Saboteur content.
3. Char budget enforced at diff-apply time from the harness-owned ledger;
   overdraft rejected atomically (ledger.debit raises before any mutation).
4. Audit log: every proposal - accepted or rejected - is appended with match
   provenance to an append-only JSONL.
5. Human review valve: config-driven, above a size threshold or always.
6. No self-scoring: closed by 1+3, not by trust.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from puppy_bench.config import settings
from puppy_bench.evolution.ledger import BudgetLedger, OverdraftError
from puppy_bench.evolution.lineage import LineageRepo
from puppy_bench.models import SaboteurGeneration

ALLOWED_PREFIXES = ("agents/", "playbook/", "helpers/")

_DIFF_PATH_RE = re.compile(r"^(?:---|\+\+\+) (?:[ab]/)?(\S+)", re.MULTILINE)


def diff_touched_paths(diff_text: str) -> set[str]:
    return {p for p in _DIFF_PATH_RE.findall(diff_text) if p != "/dev/null"}


def diff_char_cost(diff_text: str) -> int:
    """Budget accounting: chars on added + removed lines (excluding the
    leading +/- markers and pure diff metadata)."""
    cost = 0
    for line in diff_text.splitlines():
        if line.startswith(("+++", "---", "@@", "diff ", "index ")):
            continue
        if line.startswith(("+", "-")):
            cost += len(line) - 1
    return cost


@dataclass(frozen=True)
class ProposalDecision:
    accepted: bool
    reason: str
    char_cost: int = 0
    needs_human_review: bool = False


class GuardrailPipeline:
    def __init__(
        self,
        ledger: BudgetLedger,
        lineage: LineageRepo,
        audit_log_path: Path | None = None,
    ):
        self.ledger = ledger
        self.lineage = lineage
        self.audit_log_path = audit_log_path or settings.data_dir / "selfmod-audit.jsonl"
        self.audit_log_path.parent.mkdir(parents=True, exist_ok=True)

    # -- validation (pure-ish; no mutation) --------------------------------
    def review(self, diff_text: str) -> ProposalDecision:
        if not diff_text.strip():
            return ProposalDecision(False, "empty diff")
        paths = diff_touched_paths(diff_text)
        if not paths:
            return ProposalDecision(False, "no file paths found in diff")
        bad = sorted(
            p for p in paths
            if not p.startswith(ALLOWED_PREFIXES) or ".." in Path(p).parts
        )
        if bad:
            return ProposalDecision(
                False, f"diff touches paths outside the allowlist: {bad}"
            )
        cost = diff_char_cost(diff_text)
        if cost > self.ledger.balance():
            return ProposalDecision(
                False,
                f"char cost {cost} exceeds budget balance {self.ledger.balance()}",
                char_cost=cost,
            )
        needs_review = settings.self_mod_always_review or (
            cost > settings.self_mod_review_threshold_chars
        )
        return ProposalDecision(True, "ok", char_cost=cost, needs_human_review=needs_review)

    # -- application (mutating; debit-then-apply) ---------------------------
    def apply(
        self,
        diff_text: str,
        *,
        match_id: str,
        message: str,
        human_approved: bool = False,
    ) -> tuple[ProposalDecision, SaboteurGeneration | None]:
        """Full pipeline: review -> (optional human valve) -> debit -> apply
        -> commit + tag. The audit log records every outcome."""
        decision = self.review(diff_text)
        generation = self.lineage.current_generation() + 1
        if decision.accepted and decision.needs_human_review and not human_approved:
            decision = ProposalDecision(
                False,
                "held for human review (size threshold / always-review config)",
                char_cost=decision.char_cost,
                needs_human_review=True,
            )
        applied: SaboteurGeneration | None = None
        if decision.accepted:
            try:
                self.ledger.debit(
                    decision.char_cost,
                    match_id=match_id,
                    generation=generation,
                    reason=f"self-mod gen-{generation}",
                )
                applied = self.lineage.apply_generation(
                    diff_text,
                    generation=generation,
                    budget_spent=decision.char_cost,
                    message=message,
                )
            except OverdraftError as exc:  # raced balance change; stays atomic
                decision = ProposalDecision(False, str(exc), char_cost=decision.char_cost)
        self._audit(diff_text, decision, match_id=match_id, generation=generation)
        return decision, applied

    def _audit(
        self, diff_text: str, decision: ProposalDecision, *, match_id: str, generation: int
    ) -> None:
        record = {
            "at": datetime.now(UTC).isoformat(),
            "match_id": match_id,
            "target_generation": generation,
            "accepted": decision.accepted,
            "reason": decision.reason,
            "char_cost": decision.char_cost,
            "needs_human_review": decision.needs_human_review,
            "diff": diff_text,
        }
        with self.audit_log_path.open("a") as f:
            f.write(json.dumps(record) + "\n")
