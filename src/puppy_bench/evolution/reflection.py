"""Telemetry-fed Saboteur self-reflection pass.

Ref: docs/08-self-modification.md, docs/09-observability.md, issue #18.

After each batch the Saboteur reflects with:
- awareness of its own prompt/tooling (it reads its lineage repo tree), and
- harness-prepared telemetry SUMMARIES: which sabotages died at the gate and
  why, which bug classes got fixed fastest, winning Solvers' tool-call
  sequences.

Boundary (enforced by construction): this module consumes structured
``MatchResult``/gate data the harness already holds and produces plain-text
summaries - the Saboteur never gets query access to the telemetry backend
(it contains oracle/manifest details and scoring internals).

Output: a proposed unified diff, fed into the issue-#17 guardrail pipeline
(``GuardrailPipeline.apply``). This module never applies anything itself.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from statistics import mean

from puppy_bench.evolution.guardrails import GuardrailPipeline, ProposalDecision
from puppy_bench.evolution.lineage import LineageRepo
from puppy_bench.models import (
    MatchResult,
    RefereeVerdict,
    SabotageManifest,
    SaboteurGeneration,
)
from puppy_bench.saboteur.driver import AgentRunner

_DIFF_BLOCK_RE = re.compile(r"```diff\n(.*?)```", re.DOTALL)


# -- harness-prepared summaries (pure; unit-testable) ----------------------


def gate_rejection_summary(
    results: list[MatchResult], reasons: dict[str, str] | None = None
) -> str:
    """Which sabotages died at the gate, and why. ``reasons`` maps match_id
    to the Referee's rejection reason text."""
    reasons = reasons or {}
    rejected = [r for r in results if r.referee_verdict is not RefereeVerdict.CERTIFIED]
    if not rejected:
        return "No sabotages were rejected by the Referee this batch."
    verdict_counts = Counter(r.referee_verdict.value for r in rejected)
    lines = [f"Referee rejections: {len(rejected)}/{len(results)} matches."]
    for verdict, n in verdict_counts.most_common():
        lines.append(f"- {verdict}: {n}")
    samples = [reasons[r.match_id] for r in rejected if r.match_id in reasons][:5]
    if samples:
        lines.append("Sample rejection reasons:")
        lines.extend(f'  * "{s}"' for s in samples)
    return "\n".join(lines)


def bug_class_summary(
    results: list[MatchResult], manifests: dict[str, SabotageManifest]
) -> str:
    """Per bug class: how often Solvers fixed it, and how fast when they won
    (fast fixes = the class is too easy)."""
    outcomes: dict[str, list[MatchResult]] = defaultdict(list)
    for r in results:
        if not r.rated:
            continue
        manifest = manifests.get(r.instance_id)
        if manifest is None:
            continue
        for bug in manifest.bugs:
            outcomes[bug.bug_class.value].append(r)
    if not outcomes:
        return "No rated matches with manifests this batch."
    lines = ["Bug-class outcomes (fix rate; mean solver wall clock on wins):"]
    for cls, ms in sorted(
        outcomes.items(), key=lambda kv: -mean(m.solver_won for m in kv[1])
    ):
        fixed = [m for m in ms if m.solver_won]
        speed = f"{mean(m.wall_clock_seconds for m in fixed):.0f}s" if fixed else "n/a"
        lines.append(f"- {cls}: fixed {len(fixed)}/{len(ms)}; mean win time {speed}")
    return "\n".join(lines)


def winning_solver_summary(
    results: list[MatchResult], tool_sequences: dict[str, list[str]] | None = None
) -> str:
    """What beat you: winning solver ids + (optional) their tool-call
    sequences, pre-extracted by the harness from telemetry (queries.sql 2b)."""
    wins = [r for r in results if r.solver_won]
    if not wins:
        return "No Solver won a match this batch. Your sabotages held."
    lines = [f"Solvers won {len(wins)}/{len(results)} matches."]
    by_solver = Counter(r.solver_id for r in wins)
    for solver_id, n in by_solver.most_common():
        lines.append(f"- {solver_id}: {n} wins")
    for match_id, seq in list((tool_sequences or {}).items())[:3]:
        lines.append(f"Tool sequence for winning match {match_id}: {' -> '.join(seq[:25])}")
    return "\n".join(lines)


def build_telemetry_summary(
    results: list[MatchResult],
    manifests: dict[str, SabotageManifest],
    *,
    rejection_reasons: dict[str, str] | None = None,
    tool_sequences: dict[str, list[str]] | None = None,
) -> str:
    """The full harness-prepared reflection input. Summaries only - no raw
    telemetry, no oracle contents, no scoring internals."""
    return "\n\n".join(
        [
            gate_rejection_summary(results, rejection_reasons),
            bug_class_summary(results, manifests),
            winning_solver_summary(results, tool_sequences),
        ]
    )


# -- the reflection pass itself --------------------------------------------

_REFLECTION_PROMPT = """\
## Self-reflection (batch post-mortem)

You are the puppy-bench Saboteur reflecting on your last batch. Your own
prompt, playbook, and helper code are in this directory - read them.

Your files:
{tree}

## Harness-prepared telemetry summary

{summary}

## Instructions

Propose ONE self-modification as a unified diff against this directory
(paths relative to its root: agents/, playbook/, helpers/ only). Spend your
character budget where the summary shows weakness: gate rejections you keep
repeating, bug classes that get fixed too fast, solver tactics you should
anticipate. Keep the diff minimal - budget is charged per changed character.

Output the diff inside a single fenced block:

```diff
--- a/playbook/NOTES.md
+++ b/playbook/NOTES.md
...
```
"""


def extract_diff(agent_output: str) -> str:
    """Pull the proposed unified diff out of the agent's reply. Empty string
    when no well-formed diff block exists (a no-op reflection is fine)."""
    m = _DIFF_BLOCK_RE.search(agent_output)
    if not m:
        return ""
    diff = m.group(1).strip()
    return diff + "\n" if diff else ""


def reflect(
    lineage: LineageRepo,
    summary: str,
    run_agent: AgentRunner,
) -> str:
    """Run the reflection agent over the lineage repo; return the proposed
    diff (possibly empty). Read-only: the agent works on the lineage tree,
    but only the guardrail pipeline may change generation state."""
    prompt = _REFLECTION_PROMPT.format(tree=lineage.read_tree_summary(), summary=summary)
    # code-puppy resolves --agent by NAME (from ~/.code_puppy/agents), not
    # by path; the runner is responsible for making the lineage's agents/
    # dir discoverable there (e.g. a shadow mount, like full_flow does).
    try:
        agent_name = json.loads(lineage.agent_json_path().read_text())["name"]
    except (OSError, json.JSONDecodeError, KeyError):
        agent_name = "saboteur"
    command = ["code-puppy", "--agent", agent_name, "-p", prompt]
    result = run_agent(command, lineage.path)
    if result.timed_out or result.exit_code != 0:
        return ""
    return extract_diff(result.stdout)


def reflect_and_propose(
    lineage: LineageRepo,
    pipeline: GuardrailPipeline,
    *,
    results: list[MatchResult],
    manifests: dict[str, SabotageManifest],
    run_agent: AgentRunner,
    match_id: str,
    rejection_reasons: dict[str, str] | None = None,
    tool_sequences: dict[str, list[str]] | None = None,
    human_approved: bool = False,
) -> tuple[ProposalDecision, SaboteurGeneration | None]:
    """Full pass: summarize -> reflect -> guardrail-review/apply.

    ``match_id`` ties the ledger debit + audit entry to batch provenance.
    """
    summary = build_telemetry_summary(
        results,
        manifests,
        rejection_reasons=rejection_reasons,
        tool_sequences=tool_sequences,
    )
    diff = reflect(lineage, summary, run_agent)
    if not diff:
        return ProposalDecision(False, "reflection produced no diff"), None
    return pipeline.apply(
        diff,
        match_id=match_id,
        message="telemetry-fed reflection",
        human_approved=human_approved,
    )
