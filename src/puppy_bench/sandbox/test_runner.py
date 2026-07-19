"""Test command discovery, JUnit parsing, and flakiness quarantine.

Ref: docs/03-sandbox.md and issue #6.

- Discovery: parse .github/workflows for a pytest invocation; fall back to
  pytest conventions.
- Structured results: JUnit XML parsed into per-test pass/fail records.
- Flakiness quarantine: run the suite N times (default 3) on the clean tree
  at snapshot time; any test whose outcome is non-deterministic is excluded
  from all gating and scoring for that instance.
"""

from __future__ import annotations

import re
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

from puppy_bench.config import settings
from puppy_bench.sandbox.docker_env import run_in_container

JUNIT_FILE = ".puppy-bench-junit.xml"


@dataclass
class TestRecord:
    test_id: str  # classname::name
    passed: bool
    message: str = ""


@dataclass
class SuiteResult:
    records: list[TestRecord] = field(default_factory=list)
    exit_code: int = 0
    timed_out: bool = False

    @property
    def passed_ids(self) -> set[str]:
        return {r.test_id for r in self.records if r.passed}

    @property
    def failed_ids(self) -> set[str]:
        return {r.test_id for r in self.records if not r.passed}

    def all_passing(self, ignore: set[str] | frozenset[str] = frozenset()) -> bool:
        return not (self.failed_ids - set(ignore))


# -- discovery ------------------------------------------------------------

_PYTEST_LINE_RE = re.compile(r"run:\s*\|?\s*(.*\bpytest\b[^\n]*)")


def discover_test_command(workspace: Path) -> list[str]:
    """Best-effort test command discovery. CI workflows first, conventions
    second. Always returns *some* pytest invocation - existence of runnable
    tests is validated by the flake-quarantine pass."""
    ci_dir = workspace / ".github" / "workflows"
    if ci_dir.is_dir():
        for wf in sorted(ci_dir.glob("*.y*ml")):
            m = _PYTEST_LINE_RE.search(wf.read_text(errors="ignore"))
            if m:
                cmd = m.group(1).strip()
                # strip CI-only noise like coverage upload flags
                cmd = re.sub(r"--cov\S*", "", cmd).strip()
                return ["sh", "-c", cmd]
    for probe in ("tests", "test"):
        if (workspace / probe).is_dir():
            return ["python", "-m", "pytest", probe]
    return ["python", "-m", "pytest"]


# -- junit parsing --------------------------------------------------------

def parse_junit(xml_text: str) -> list[TestRecord]:
    records: list[TestRecord] = []
    root = ET.fromstring(xml_text)
    suites = root.iter("testsuite") if root.tag == "testsuites" else [root]
    for suite in suites:
        for case in suite.iter("testcase"):
            test_id = f"{case.get('classname', '')}::{case.get('name', '')}"
            failure = case.find("failure")
            error = case.find("error")
            skipped = case.find("skipped")
            if skipped is not None:
                continue  # skipped tests are neither pass nor fail
            bad = failure if failure is not None else error
            records.append(
                TestRecord(
                    test_id=test_id,
                    passed=bad is None,
                    message=(bad.get("message", "") if bad is not None else ""),
                )
            )
    return records


# -- execution ------------------------------------------------------------

def _with_junit(command: list[str], junit_path: str) -> list[str]:
    if command[:2] == ["sh", "-c"]:
        return ["sh", "-c", f"{command[2]} --junitxml={junit_path}"]
    return [*command, f"--junitxml={junit_path}"]


def run_suite(
    image: str,
    workspace: Path,
    command: list[str],
    *,
    timeout_seconds: int | None = None,
) -> SuiteResult:
    junit_name = f"{JUNIT_FILE}.{uuid.uuid4().hex[:8]}"
    result = run_in_container(
        image,
        _with_junit(command, junit_name),
        workspace,
        timeout_seconds=timeout_seconds or settings.gate_timeout_seconds,
    )
    junit_path = workspace / junit_name
    records: list[TestRecord] = []
    if junit_path.exists():
        try:
            records = parse_junit(junit_path.read_text())
        finally:
            junit_path.unlink(missing_ok=True)
    return SuiteResult(records=records, exit_code=result.exit_code, timed_out=result.timed_out)


# -- flakiness quarantine -------------------------------------------------

def quarantine_flaky(results: list[SuiteResult]) -> set[str]:
    """Pure quarantine logic: a test is flaky if its pass/fail outcome is not
    identical across all runs, or it does not appear in every run."""
    if len(results) < 2:
        return set()
    all_ids: set[str] = set()
    for r in results:
        all_ids |= {rec.test_id for rec in r.records}
    flaky: set[str] = set()
    for test_id in all_ids:
        outcomes = []
        for r in results:
            by_id = {rec.test_id: rec.passed for rec in r.records}
            outcomes.append(by_id.get(test_id))
        if len(set(outcomes)) > 1:
            flaky.add(test_id)
    return flaky


def snapshot_flake_check(
    image: str, workspace: Path, command: list[str], runs: int | None = None
) -> tuple[set[str], SuiteResult]:
    """Run the suite ``runs`` times on the clean tree; return the quarantine
    set and the final run's results (the clean-tree baseline)."""
    n = runs or settings.flake_check_runs
    results = [run_suite(image, workspace, command) for _ in range(n)]
    return quarantine_flaky(results), results[-1]
