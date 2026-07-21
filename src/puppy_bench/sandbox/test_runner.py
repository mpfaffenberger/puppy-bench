"""Test command discovery, JUnit parsing, and flakiness quarantine.

Ref: docs/03-sandbox.md and issues #6 / #24.

- Discovery: parse .github/workflows for the ecosystem's test invocation;
  fall back to per-language conventions (`ecosystems` registry).
- Structured results: JUnit XML parsed into per-test pass/fail records.
  Ecosystems without a native JUnit emitter get a synthesized suite-level
  record from the exit code, so downstream gating/scoring stays uniform.
- Flakiness quarantine: run the suite N times (default 3) on the clean tree
  at snapshot time; any test whose outcome is non-deterministic is excluded
  from all gating and scoring for that instance.
"""

from __future__ import annotations

import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

from puppy_bench.config import settings
from puppy_bench.sandbox.docker_env import run_in_container
from puppy_bench.sandbox.ecosystems import by_language

#: Bland name: the workspace's own test code can observe argv during
#: referee runs; don't hand it a benchmark marker to key off.
JUNIT_FILE = ".tmp-junit.xml"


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

def discover_test_command(workspace: Path, language: str = "python") -> list[str]:
    """Best-effort test command discovery. CI workflows first, per-language
    conventions second. Always returns *some* invocation - existence of
    runnable tests is validated by the flake-quarantine pass."""
    eco = by_language(language)
    ci_dir = workspace / ".github" / "workflows"
    if ci_dir.is_dir():
        for wf in sorted(ci_dir.glob("*.y*ml")):
            m = eco.test_line_re.search(wf.read_text(errors="ignore"))
            if m:
                # GitHub expressions are meaningful only inside Actions;
                # replaying `${{ matrix.args }}` literally produces bogus
                # pytest paths/flags. Prefer the deterministic fallback.
                raw = m.group(1).strip()
                if "${{" in raw:
                    continue
                # strip CI-only noise and normalize package-manager wrappers
                cmd = eco.strip_ci_noise(raw)
                return ["sh", "-c", cmd]
    return eco.fallback_test_command(workspace)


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

def _with_junit(command: list[str], junit_path: str, language: str = "python") -> list[str]:
    return by_language(language).junit_wrap(command, junit_path)


def run_suite(
    image: str,
    workspace: Path,
    command: list[str],
    *,
    timeout_seconds: int | None = None,
    language: str = "python",
) -> SuiteResult:
    junit_name = f"{JUNIT_FILE}.{uuid.uuid4().hex[:8]}"
    result = run_in_container(
        image,
        _with_junit(command, junit_name, language),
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
    if not records:
        # No JUnit output (ecosystem without an emitter, or the runner
        # crashed pre-collection): synthesize one suite-level record so
        # gating and scoring see a uniform shape. Carry the output tail -
        # a bare 'suite::exit' cost us a debugging safari once.
        tail = (result.stderr or result.stdout)[-600:]
        records = [
            TestRecord(
                test_id="suite::exit",
                passed=result.exit_code == 0,
                message=f"synthesized from exit code (no JUnit output); "
                        f"output tail: {tail}",
            )
        ]
    return SuiteResult(records=records, exit_code=result.exit_code, timed_out=result.timed_out)


def baseline_is_usable(
    result: SuiteResult,
    quarantined: set[str] | frozenset[str] = frozenset(),
    *,
    min_tests: int | None = None,
) -> bool:
    """Quality floor for catalog/benchmark admission.

    A synthesized ``suite::exit`` record is diagnostic compatibility, not
    evidence of a useful test suite. Require real JUnit cases and enough of
    them to support meaningful hidden-oracle work.
    """
    minimum = settings.min_baseline_tests if min_tests is None else min_tests
    real_records = [r for r in result.records if r.test_id != "suite::exit"]
    return (
        result.exit_code == 0
        and len(real_records) >= minimum
        and result.all_passing(quarantined)
    )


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
    results = []
    for _ in range(n):
        result = run_suite(image, workspace, command)
        results.append(result)
        if result.exit_code != 0 and not result.passed_ids:
            # Fatal: the suite can't even run (no JUnit, or everything
            # errored). Repeats add cost, not information.
            break
    return quarantine_flaky(results), results[-1]
