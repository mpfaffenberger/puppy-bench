"""JUnit parsing, discovery, flakiness quarantine (issue #20 <- #6)."""

from pathlib import Path

from puppy_bench.sandbox.test_runner import (
    SuiteResult,
    TestRecord,
    _with_junit,
    baseline_is_usable,
    discover_test_command,
    parse_junit,
    quarantine_flaky,
)

JUNIT = """<?xml version="1.0"?>
<testsuites>
  <testsuite name="pytest">
    <testcase classname="tests.test_a" name="test_ok"/>
    <testcase classname="tests.test_a" name="test_bad">
      <failure message="boom"/>
    </testcase>
    <testcase classname="tests.test_a" name="test_skip">
      <skipped/>
    </testcase>
  </testsuite>
</testsuites>
"""


def test_parse_junit_pass_fail_skip():
    records = parse_junit(JUNIT)
    by_id = {r.test_id: r for r in records}
    assert by_id["tests.test_a::test_ok"].passed
    assert not by_id["tests.test_a::test_bad"].passed
    assert by_id["tests.test_a::test_bad"].message == "boom"
    assert "tests.test_a::test_skip" not in by_id  # neither pass nor fail


def test_discover_from_ci_workflow(tmp_path: Path):
    wf = tmp_path / ".github" / "workflows"
    wf.mkdir(parents=True)
    (wf / "ci.yml").write_text(
        "steps:\n  - run: |\n      python -m pytest tests -x --cov=pkg\n"
    )
    cmd = discover_test_command(tmp_path)
    assert cmd[:2] == ["sh", "-c"]
    assert "pytest" in cmd[2] and "--cov" not in cmd[2]


def test_discover_ignores_unresolved_actions_expressions(tmp_path: Path):
    wf = tmp_path / ".github" / "workflows"
    wf.mkdir(parents=True)
    (tmp_path / "tests").mkdir()
    (wf / "ci.yml").write_text(
        "steps:\n  - run: uv run pytest ${{ matrix.pytest_args }}\n"
    )
    assert discover_test_command(tmp_path) == ["python", "-m", "pytest", "tests"]


def test_discover_normalizes_uv_run_pytest(tmp_path: Path):
    wf = tmp_path / ".github" / "workflows"
    wf.mkdir(parents=True)
    (wf / "ci.yml").write_text("steps:\n  - run: uv run pytest tests -q\n")
    assert discover_test_command(tmp_path)[2] == "python -m pytest tests -q"


def test_discover_falls_back_to_conventions(tmp_path: Path):
    (tmp_path / "tests").mkdir()
    assert discover_test_command(tmp_path) == ["python", "-m", "pytest", "tests"]
    assert discover_test_command(tmp_path / "tests") == ["python", "-m", "pytest"]


def test_with_junit_handles_both_command_shapes():
    listed = _with_junit(["python", "-m", "pytest"], "j.xml")
    assert "--junitxml=j.xml" in listed
    assert listed[-2:] == ["-p", "no:cacheprovider"]
    sh = _with_junit(["sh", "-c", "pytest tests"], "j.xml")
    assert "--junitxml=j.xml" in sh[2] and "no:cacheprovider" in sh[2]


def _suite(outcomes: dict[str, bool]) -> SuiteResult:
    return SuiteResult(records=[TestRecord(k, v) for k, v in outcomes.items()])


def test_baseline_quality_rejects_synthetic_and_tiny_suites():
    synthetic = SuiteResult(records=[TestRecord("suite::exit", True)], exit_code=0)
    assert not baseline_is_usable(synthetic, min_tests=1)
    tiny = _suite({"a": True})
    assert not baseline_is_usable(tiny, min_tests=2)
    assert baseline_is_usable(tiny, min_tests=1)
    failed_exit = SuiteResult(records=[TestRecord("a", True)], exit_code=1)
    assert not baseline_is_usable(failed_exit, min_tests=1)


def test_quarantine_flaky_detects_flips_and_disappearances():
    runs = [
        _suite({"a": True, "b": True, "c": True}),   # b flips below
        _suite({"a": True, "b": False, "c": True}),
        _suite({"a": True, "b": True}),               # c disappears
    ]
    assert quarantine_flaky(runs) == {"b", "c"}


def test_quarantine_needs_multiple_runs():
    assert quarantine_flaky([_suite({"a": True})]) == set()
