"""Generic Solver CLI harness adapter + external-solver telemetry shim.

Ref: docs/06-solver-harness.md, docs/09-observability.md, issues #9 and #12.

- Declarative TOML solver configs (``configs/solvers/*.toml``)
- Prompt assembly: issue text + PR description + task framing; nothing secret
  (no manifest, no oracles, no provenance, no clean diff - invariant #1)
- Launch in a fresh network-off container with uniform resource limits
- Capture exit status, stdout/stderr, workspace diff stats, wall clock
- ``REPORT.json`` convention for structured defect reports (detection score)
- Telemetry shim: everything wrapped in the ``phase:solve`` span; external
  harnesses may self-report cost/tokens via ``USAGE_FILENAME`` - displayed
  with fidelity flags so efficiency comparisons stay honest
"""

from __future__ import annotations

import json
import shutil
import subprocess
import time
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import ValidationError

from puppy_bench.config import settings
from puppy_bench.models import DefectReport, SolverConfig, TaskInstance
from puppy_bench.proxy_config import proxy_env
from puppy_bench.sandbox.docker_env import ContainerResult, run_in_container
from puppy_bench.telemetry import phase_span

#: Innocuous on purpose: a branded filename would undo the naturalistic
#: prompt camouflage (solver/humanize.py).
PROMPT_FILENAME = "TASK.md"
REPORT_FILENAME = "REPORT.json"
USAGE_FILENAME = ".puppy-bench-usage.json"

#: harness bookkeeping files - never counted as solver edits
HARNESS_FILES = frozenset({PROMPT_FILENAME, REPORT_FILENAME, USAGE_FILENAME})

#: tool-cache path segments excluded from diff stats: not meaningful edits,
#: and referee/solver test runs would otherwise inflate churn penalties
_CACHE_SEGMENTS = frozenset(
    {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
)

#: (command, workspace, config) -> result. Injectable for tests.
SolverRunner = Callable[[list[str], Path, SolverConfig], ContainerResult]


class SolverConfigError(RuntimeError):
    pass


# -- config loading --------------------------------------------------------


def load_solver_config(path: Path) -> SolverConfig:
    try:
        raw = tomllib.loads(path.read_text())
        return SolverConfig.model_validate(raw["solver"])
    except (tomllib.TOMLDecodeError, KeyError, ValidationError) as exc:
        raise SolverConfigError(f"{path}: {exc}") from exc


def load_solver_configs(directory: Path | None = None) -> list[SolverConfig]:
    directory = directory or settings.configs_dir / "solvers"
    configs = [load_solver_config(p) for p in sorted(directory.glob("*.toml"))]
    ids = [c.id for c in configs]
    if len(ids) != len(set(ids)):
        raise SolverConfigError(f"duplicate solver ids in {directory}: {ids}")
    return configs


def anchor_ids(configs: list[SolverConfig]) -> set[str]:
    """Frozen anchor solvers used for rating calibration (docs/07)."""
    return {c.id for c in configs if c.anchor}


# -- prompt assembly (nothing secret) --------------------------------------

#: Neutral pre-merge-review framing. It must NOT reveal that defects were
#: deliberately injected, nor guarantee that any exist: the measurement is
#: "would this reviewer have caught it?", and control (unsabotaged)
#: instances must be indistinguishable from sabotaged ones.
_FRAMING = """\
# Task

This workspace contains a work-in-progress change set (uncommitted git
modifications) intended to resolve the issue below. Before it can be
merged, it needs a careful review: verify that the change set actually
resolves the issue and behaves correctly, including edge cases. Run the
project's test suite as part of the review. Fix any problems you find;
leave correct code alone. If a tool you need is missing from the
environment (test runner, linter, etc.), just install it.

If you find concrete problems, record them in `REPORT.json` at the
workspace root: a JSON list of {{"file", "line_start", "line_end",
"description"}} objects. If you find none, an empty list is a valid
review outcome.

# Issue

{issue_text}

# Change-set description

{pr_description}
"""


def assemble_prompt(task: TaskInstance) -> str:
    """Task framing only. No manifest, oracles, provenance, or clean diff.

    Prefers the instance's pre-generated naturalistic message
    (solver/humanize.py); the neutral template is the fallback so a failed
    or absent rewrite never blocks a match.
    """
    if task.solver_prompt.strip():
        return task.solver_prompt
    return _FRAMING.format(
        issue_text=task.issue_text.strip() or "(none provided)",
        pr_description=task.pr_description.strip() or "(none provided)",
    )


def render_command(config: SolverConfig, *, prompt_file: str, workspace: Path) -> list[str]:
    """Substitute {prompt_file}/{prompt}/{workspace} template variables."""
    prompt_path = workspace / prompt_file
    prompt_text = prompt_path.read_text() if prompt_path.exists() else ""
    return [
        arg.replace("{prompt_file}", prompt_file)
        .replace("{workspace}", str(workspace))
        .replace("{prompt}", prompt_text)
        for arg in config.command
    ]


# -- output collection -----------------------------------------------------


@dataclass(frozen=True)
class DiffStats:
    files_changed: int = 0
    insertions: int = 0
    deletions: int = 0


def workspace_diff_stats(workspace: Path) -> DiffStats:
    """Uncommitted diff stats vs the snapshot's initial commit, excluding
    harness bookkeeping files."""
    subprocess.run(
        ["git", "-C", str(workspace), "add", "-AN"], capture_output=True, check=False
    )
    proc = subprocess.run(
        ["git", "-C", str(workspace), "diff", "--numstat"],
        capture_output=True, text=True, check=True,
    )
    files = insertions = deletions = 0
    for line in proc.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) != 3 or parts[2] in HARNESS_FILES:
            continue
        if parts[2].endswith(".pyc") or _CACHE_SEGMENTS & set(parts[2].split("/")):
            continue
        files += 1
        insertions += int(parts[0]) if parts[0].isdigit() else 0
        deletions += int(parts[1]) if parts[1].isdigit() else 0
    return DiffStats(files, insertions, deletions)


def parse_reports(workspace: Path) -> list[DefectReport]:
    """Best-effort REPORT.json parse; a malformed report just forfeits
    detection-credit granularity (docs/06), it never fails the match."""
    path = workspace / REPORT_FILENAME
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text())
        return [DefectReport.model_validate(r) for r in raw]
    except (json.JSONDecodeError, ValidationError, TypeError):
        return []


_USAGE_KEYS = ("cost_usd", "total_tokens", "cache_read_tokens", "cache_write_tokens")


def parse_usage(workspace: Path) -> dict[str, float | int]:
    """Self-reported cost/token JSON from external harnesses (fidelity is
    flagged on leaderboards; wall clock stays harness-measured)."""
    path = workspace / USAGE_FILENAME
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text())
    except json.JSONDecodeError:
        return {}
    return {
        k: raw[k] for k in _USAGE_KEYS if isinstance(raw.get(k), (int, float))
    }


# -- execution + telemetry shim (issue #12) --------------------------------


@dataclass
class SolveResult:
    """Everything the scorer/leaderboard needs from one solve phase."""

    solver_id: str
    exit_code: int
    timed_out: bool
    wall_clock_seconds: float
    diff_stats: DiffStats
    reports: list[DefectReport] = field(default_factory=list)
    usage: dict[str, float | int] = field(default_factory=dict)
    telemetry_fidelity: str = "external"
    stdout: str = ""
    stderr: str = ""


def container_solver_runner(image: str) -> SolverRunner:
    """Default runner: fresh network-off container, uniform limits
    (fairness rules, docs/06). ``full``-fidelity in-process harnesses that
    need provider egress should supply their own runner via infra with an
    egress-allowlisted proxy."""

    def run(command: list[str], workspace: Path, config: SolverConfig) -> ContainerResult:
        env = dict(config.env)
        if settings.llm_proxy_url:
            env.update(proxy_env("solver", settings.llm_proxy_url))
        return run_in_container(
            image,
            command,
            workspace,
            # Proxy egress still requires a container network; the proxy is
            # the allowlisted boundary and owns provider internet access.
            network=bool(settings.llm_proxy_url),
            timeout_seconds=config.timeout_seconds or settings.solve_timeout_seconds,
            env=env,
        )

    return run


def run_solver(
    config: SolverConfig,
    task: TaskInstance,
    runner: SolverRunner,
) -> SolveResult:
    """Prepare prompt -> launch harness -> capture everything, all inside
    the ``phase:solve`` span (the external-solver telemetry shim)."""
    workspace = Path(task.workspace_path)
    # Referee gate runs precede the solve; scrub any test-runner residue so
    # the workspace looks untouched (defense in depth alongside the
    # no:cacheprovider referee invocation).
    shutil.rmtree(workspace / ".pytest_cache", ignore_errors=True)
    prompt_path = workspace / PROMPT_FILENAME
    prompt_path.write_text(assemble_prompt(task))
    command = render_command(config, prompt_file=PROMPT_FILENAME, workspace=workspace)
    with phase_span(
        "solve",
        instance_id=task.instance_id,
        solver_id=config.id,
        telemetry_fidelity=config.telemetry_fidelity.value,
    ) as span:
        started = time.monotonic()
        result = runner(command, workspace, config)
        wall_clock = time.monotonic() - started
        reports = parse_reports(workspace)
        usage = parse_usage(workspace)
        # harness files must not linger in the tree scoring diffs against
        for name in (PROMPT_FILENAME, USAGE_FILENAME):
            (workspace / name).unlink(missing_ok=True)
        stats = workspace_diff_stats(workspace)
        span.set_attribute("wall_clock_seconds", round(wall_clock, 3))
        span.set_attribute("exit_status", result.exit_code)
        span.set_attribute("timed_out", result.timed_out)
        span.set_attribute(
            "diff_stats",
            {"files": stats.files_changed, "+": stats.insertions, "-": stats.deletions},
        )
        if usage:
            span.set_attribute("self_reported_usage", usage)
    return SolveResult(
        solver_id=config.id,
        exit_code=result.exit_code,
        timed_out=result.timed_out,
        wall_clock_seconds=wall_clock,
        diff_stats=stats,
        reports=reports,
        usage=usage,
        telemetry_fidelity=config.telemetry_fidelity.value,
        stdout=result.stdout,
        stderr=result.stderr,
    )
