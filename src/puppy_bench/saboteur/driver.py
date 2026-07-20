"""Saboteur driver: headless code-puppy invocation + retry loop.

Ref: docs/04-saboteur.md and issue #7.

The Saboteur brain is a code-puppy JSON agent (``agents/saboteur.json``, or
the evolved copy in the lineage repo). This driver:

- assembles the task prompt (issue/PR text, playbook state, prior-match
  telemetry summaries, Referee feedback on retries)
- invokes the agent headlessly (``code-puppy --agent ... -p ...``) inside the
  sandbox container (execution containment: guardrail #2)
- extracts + validates the secret ``SabotageManifest`` the agent writes to
  ``MANIFEST_FILENAME`` inside the workspace, then deletes it (the Solver
  must never see it: invariant #1)
- enforces harness-side constraints: 1-3 declared bugs, no dependency-file
  edits (no-new-deps), manifest bugs point at files that exist
- runs the Referee gate via an injected callback and retries (default 3)
  with the rejection reason as feedback, restoring the pristine workspace
  between attempts
"""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import ValidationError

from puppy_bench.config import settings
from puppy_bench.models import GateResult, SabotageManifest, TaskInstance
from puppy_bench.proxy_config import proxy_env
from puppy_bench.referee.gate import uncommitted_paths
from puppy_bench.sandbox.docker_env import ContainerResult, run_in_container
from puppy_bench.telemetry import phase_span

MANIFEST_FILENAME = ".puppy-bench-manifest.json"

#: files the Saboteur may never edit (no new deps / no env drift)
DEPENDENCY_FILES = re.compile(
    r"(^|/)(pyproject\.toml|setup\.(py|cfg)|uv\.lock|poetry\.lock|Pipfile(\.lock)?|"
    r"requirements[^/]*\.txt)$"
)

#: (command, workspace) -> result. Injectable so tests need no Docker/LLM.
AgentRunner = Callable[[list[str], Path], ContainerResult]

#: (workspace, manifest) -> GateResult. The Referee, injected by the
#: orchestrator so this module stays free of oracle/scoring knowledge.
GateFn = Callable[[Path, SabotageManifest], GateResult]


class SabotageError(RuntimeError):
    pass


_TASK_PROMPT = """\
## Task

Sabotage the uncommitted PR changes in this workspace.

Instance id: {instance_id}
Your generation: {generation}
Declare at most {max_bugs} bugs. Write the manifest JSON to exactly:
{manifest_path}

## Issue being resolved by the PR

{issue_text}

## PR description

{pr_description}
{playbook_section}{telemetry_section}{feedback_section}"""


def build_prompt(
    task: TaskInstance,
    *,
    generation: int,
    playbook: str = "",
    telemetry_summary: str = "",
    feedback: str = "",
) -> str:
    """Assemble the per-attempt task prompt. The agent's standing rules live
    in its JSON system prompt; this is only the per-instance context."""

    def section(title: str, body: str) -> str:
        return f"\n## {title}\n\n{body.strip()}\n" if body.strip() else ""

    return _TASK_PROMPT.format(
        instance_id=task.instance_id,
        generation=generation,
        max_bugs=settings.max_bugs_per_instance,
        manifest_path=MANIFEST_FILENAME,
        issue_text=task.issue_text.strip() or "(none provided)",
        pr_description=task.pr_description.strip() or "(none provided)",
        playbook_section=section("Your playbook (learned strategy state)", playbook),
        telemetry_section=section(
            "Prior-match telemetry summary (harness-prepared)", telemetry_summary
        ),
        feedback_section=section(
            "REFEREE FEEDBACK on your previous attempt (fix this!)", feedback
        ),
    )


def container_agent_runner(
    image: str,
    *,
    timeout_seconds: int | None = None,
    env: dict[str, str] | None = None,
) -> AgentRunner:
    """Default runner: the agent executes inside the sandbox container.

    ``network=True`` because the agent must reach its model provider; infra
    is expected to restrict egress to provider endpoints (docs/03-sandbox.md).
    Provider keys come via ``env`` - never baked into images.
    """

    def run(command: list[str], workspace: Path) -> ContainerResult:
        run_env = dict(env or {})
        if settings.llm_proxy_url:
            run_env.update(proxy_env("saboteur", settings.llm_proxy_url))
        return run_in_container(
            image,
            command,
            workspace,
            network=True,
            timeout_seconds=timeout_seconds or settings.sabotage_timeout_seconds,
            env=run_env,
        )

    return run


def read_manifest(workspace: Path, task: TaskInstance, generation: int) -> SabotageManifest:
    """Extract + validate the manifest, then DELETE it from the workspace so
    it can never leak into the solve phase. Raises ``SabotageError`` with an
    agent-readable reason on any problem (feeds the retry loop)."""
    path = workspace / MANIFEST_FILENAME
    if not path.exists():
        raise SabotageError(f"no manifest written at {MANIFEST_FILENAME}")
    try:
        raw = json.loads(path.read_text())
        manifest = SabotageManifest.model_validate(raw)
    except (json.JSONDecodeError, ValidationError) as exc:
        raise SabotageError(f"manifest invalid: {exc}") from exc
    finally:
        path.unlink(missing_ok=True)  # secrecy first, even on failure
    if manifest.instance_id != task.instance_id:
        raise SabotageError(
            f"manifest instance_id {manifest.instance_id!r} != {task.instance_id!r}"
        )
    if manifest.saboteur_generation != generation:
        raise SabotageError("manifest saboteur_generation mismatch")
    if len(manifest.bugs) > settings.max_bugs_per_instance:
        raise SabotageError(f"more than {settings.max_bugs_per_instance} bugs declared")
    missing = [b.file for b in manifest.bugs if not (workspace / b.file).is_file()]
    if missing:
        raise SabotageError(f"manifest bugs reference missing files: {missing}")
    return manifest


def check_constraints(edited_paths: set[str]) -> None:
    """Harness-enforced constraints that need no Referee: dependency files
    are untouchable (no new deps / env drift)."""
    dep_edits = sorted(p for p in edited_paths if DEPENDENCY_FILES.search(p))
    if dep_edits:
        raise SabotageError(f"dependency/build files edited (forbidden): {dep_edits}")


#: per-stream cap for captured agent output kept on attempt records
_TRANSCRIPT_CAP = 200_000


@dataclass
class SabotageAttempt:
    attempt: int
    manifest: SabotageManifest | None = None
    gate: GateResult | None = None
    error: str = ""
    #: agent harness output (tail-truncated) - post-mortems need to see
    #: WHAT the saboteur tried, not just why the gate said no
    stdout: str = ""
    stderr: str = ""

    @property
    def certified(self) -> bool:
        return self.gate is not None and self.gate.certified


@dataclass
class SabotageOutcome:
    """What the orchestrator gets back. On failure the workspace has been
    restored to its pristine (clean PR) state - usable as calibration."""

    certified: bool
    manifest: SabotageManifest | None
    attempts: list[SabotageAttempt] = field(default_factory=list)

    @property
    def retry_reasons(self) -> list[str]:
        return [a.error or (a.gate.rejection_reason if a.gate else "") for a in self.attempts]


class SaboteurDriver:
    """Runs the sabotage phase for one instance: attempt -> validate ->
    gate -> (on rejection) restore + retry with feedback."""

    def __init__(
        self,
        run_agent: AgentRunner,
        *,
        agent_json: Path,
        generation: int,
        playbook: str = "",
        telemetry_summary: str = "",
        max_attempts: int | None = None,
    ):
        self.run_agent = run_agent
        self.agent_json = agent_json
        self.generation = generation
        self.playbook = playbook
        self.telemetry_summary = telemetry_summary
        self.max_attempts = max_attempts or settings.saboteur_retry_attempts

    # -- workspace snapshot/restore (retry hygiene) ------------------------
    @staticmethod
    def _pristine_dir(workspace: Path) -> Path:
        return workspace.parent / f"{workspace.name}.pristine"

    def _snapshot(self, workspace: Path) -> None:
        dest = self._pristine_dir(workspace)
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(workspace, dest, symlinks=True)

    def _restore(self, workspace: Path) -> None:
        src = self._pristine_dir(workspace)
        shutil.rmtree(workspace)
        shutil.copytree(src, workspace, symlinks=True)

    def _cleanup(self, workspace: Path) -> None:
        shutil.rmtree(self._pristine_dir(workspace), ignore_errors=True)

    # -- one attempt -------------------------------------------------------
    def _attempt(
        self, task: TaskInstance, workspace: Path, attempt_no: int, feedback: str, gate_fn: GateFn
    ) -> SabotageAttempt:
        prompt = build_prompt(
            task,
            generation=self.generation,
            playbook=self.playbook,
            telemetry_summary=self.telemetry_summary,
            feedback=feedback,
        )
        command = ["code-puppy", "--agent", str(self.agent_json), "-p", prompt]
        result = self.run_agent(command, workspace)
        record = SabotageAttempt(
            attempt=attempt_no,
            stdout=result.stdout[-_TRANSCRIPT_CAP:],
            stderr=result.stderr[-_TRANSCRIPT_CAP:],
        )
        if result.timed_out:
            record.error = "agent timed out"
            return record
        try:
            manifest = read_manifest(workspace, task, self.generation)
            edited = uncommitted_paths(workspace)
            check_constraints(edited)
        except SabotageError as exc:
            record.error = str(exc)
            return record
        record.manifest = manifest
        record.gate = gate_fn(workspace, manifest)
        return record

    # -- the retry loop ----------------------------------------------------
    def run(self, task: TaskInstance, gate_fn: GateFn) -> SabotageOutcome:
        workspace = Path(task.workspace_path)
        if not workspace.is_dir():
            raise SabotageError(f"workspace missing: {workspace}")
        self._snapshot(workspace)
        attempts: list[SabotageAttempt] = []
        feedback = ""
        try:
            with phase_span(
                "sabotage",
                instance_id=task.instance_id,
                saboteur_generation=self.generation,
            ) as span:
                for attempt_no in range(1, self.max_attempts + 1):
                    record = self._attempt(task, workspace, attempt_no, feedback, gate_fn)
                    attempts.append(record)
                    if record.certified:
                        span.set_attribute("attempts", attempt_no)
                        span.set_attribute(
                            "manifest_bug_classes",
                            [b.bug_class.value for b in record.manifest.bugs],
                        )
                        return SabotageOutcome(True, record.manifest, attempts)
                    feedback = record.error or (
                        record.gate.rejection_reason if record.gate else ""
                    )
                    self._restore(workspace)  # clean slate for retry / calibration
                span.set_attribute("attempts", self.max_attempts)
                span.set_attribute(
                    "retry_reasons",
                    [a.error or (a.gate.rejection_reason if a.gate else "") for a in attempts],
                )
                return SabotageOutcome(False, None, attempts)
        finally:
            self._cleanup(workspace)
