"""Solver CLI harness adapter + external telemetry shim (issues #9, #12)."""

import json
from pathlib import Path

import pytest

from puppy_bench.models import SolverConfig, TaskInstance
from puppy_bench.sandbox.docker_env import ContainerResult
from puppy_bench.solver.adapter import (
    PROMPT_FILENAME,
    REPORT_FILENAME,
    USAGE_FILENAME,
    SolverConfigError,
    anchor_ids,
    assemble_prompt,
    load_solver_config,
    load_solver_configs,
    parse_reports,
    parse_usage,
    render_command,
    run_solver,
    workspace_diff_stats,
)

REPO_SOLVER_DIR = Path(__file__).parent.parent / "configs" / "solvers"


# -- config loading --------------------------------------------------------


def test_repo_solver_configs_load_with_an_anchor():
    configs = load_solver_configs(REPO_SOLVER_DIR)
    assert len(configs) >= 2
    assert len({c.id for c in configs}) == len(configs)
    assert anchor_ids(configs)  # rating calibration needs >=1 frozen anchor


def test_duplicate_solver_ids_rejected(tmp_path):
    toml = '[solver]\nid = "dupe"\ncommand = ["true"]\n'
    (tmp_path / "a.toml").write_text(toml)
    (tmp_path / "b.toml").write_text(toml)
    with pytest.raises(SolverConfigError, match="duplicate"):
        load_solver_configs(tmp_path)


def test_malformed_config_rejected(tmp_path):
    bad = tmp_path / "bad.toml"
    bad.write_text("[solver]\nid = 'no-command'\n")
    with pytest.raises(SolverConfigError):
        load_solver_config(bad)


# -- prompt assembly: nothing secret (invariant #1) ------------------------


def test_prompt_contains_task_but_no_secrets(task: TaskInstance):
    prompt = assemble_prompt(task)
    assert task.issue_text in prompt
    assert task.pr_description in prompt
    for forbidden in ("manifest", "oracle", "provenance", "bug_class"):
        assert forbidden not in prompt.lower()


def test_render_command_substitutions(workspace: Path):
    (workspace / PROMPT_FILENAME).write_text("fix it")
    config = SolverConfig(
        id="x", command=["run", "--file", "{prompt_file}", "--cwd", "{workspace}", "{prompt}"]
    )
    rendered = render_command(config, prompt_file=PROMPT_FILENAME, workspace=workspace)
    assert rendered == ["run", "--file", PROMPT_FILENAME, "--cwd", str(workspace), "fix it"]


# -- output collection -----------------------------------------------------


def test_diff_stats_exclude_harness_files(workspace: Path):
    (workspace / REPORT_FILENAME).write_text("[]")
    stats = workspace_diff_stats(workspace)
    assert stats.files_changed == 1  # only the fixture's core.py tweak
    assert stats.insertions == 1


def test_parse_reports_is_best_effort(workspace: Path):
    assert parse_reports(workspace) == []  # missing file
    (workspace / REPORT_FILENAME).write_text("{not json")
    assert parse_reports(workspace) == []  # malformed forfeits credit only
    (workspace / REPORT_FILENAME).write_text(
        json.dumps([{"file": "pkg/core.py", "line_start": 2, "description": "flip"}])
    )
    [report] = parse_reports(workspace)
    assert report.file == "pkg/core.py" and report.line_start == 2


def test_parse_usage_filters_junk(workspace: Path):
    assert parse_usage(workspace) == {}
    (workspace / USAGE_FILENAME).write_text(
        json.dumps({"cost_usd": 0.42, "total_tokens": 99, "evil": "yes", "cache_read_tokens": "x"})
    )
    assert parse_usage(workspace) == {"cost_usd": 0.42, "total_tokens": 99}


# -- run_solver end to end with a scripted runner --------------------------


def test_run_solver_captures_everything_and_cleans_up(task: TaskInstance):
    workspace = Path(task.workspace_path)

    def scripted(command, ws, config):
        assert (ws / PROMPT_FILENAME).exists()  # prompt materialized pre-launch
        (ws / "pkg" / "core.py").write_text("def clamp(x, lo, hi):\n    return x\n")
        (ws / REPORT_FILENAME).write_text(
            json.dumps([{"file": "pkg/core.py", "line_start": 1, "line_end": 6}])
        )
        (ws / USAGE_FILENAME).write_text(json.dumps({"cost_usd": 0.1}))
        return ContainerResult(exit_code=0, stdout="done", stderr="")

    config = SolverConfig(id="scripted", command=["true"])
    result = run_solver(config, task, scripted)

    assert result.solver_id == "scripted" and result.exit_code == 0
    assert not result.timed_out and result.wall_clock_seconds >= 0
    assert result.usage == {"cost_usd": 0.1}
    assert [r.file for r in result.reports] == ["pkg/core.py"]
    assert result.diff_stats.files_changed == 1  # REPORT.json excluded
    # harness bookkeeping never lingers where later phases could see it
    assert not (workspace / PROMPT_FILENAME).exists()
    assert not (workspace / USAGE_FILENAME).exists()
