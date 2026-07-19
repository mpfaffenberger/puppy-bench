"""Referee validity gate - immutable to the Saboteur.

Ref: docs/05-referee.md and issue #8.

A sabotage is certified only if ALL checks pass:

1. Stealth: the upstream (non-quarantined) suite passes on the sabotaged tree.
2. Reality: at least one oracle test discriminates clean vs sabotaged.
3. Scope: every edit falls within the PR's changed surface and is declared in
   the manifest (bug files) or covered by a cosmetic-perturbation note.
4. Test integrity: the test tree was not semantically weakened.

Checks 3 and 4 are pure functions over diffs/file contents so they are
unit-testable without Docker. ``run_gate`` composes everything and returns a
structured ``GateResult`` whose rejection reason feeds the Saboteur's retry
loop as learning signal.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from puppy_bench.models import GateResult, RefereeVerdict, SabotageManifest
from puppy_bench.sandbox.test_runner import SuiteResult

# -- gate policy -----------------------------------------------------------


@dataclass(frozen=True)
class GatePolicy:
    """Referee strictness knobs. The default (STRICT) preserves the classic
    invariants. DEMOLITION licenses large-scale sabotage: deleting whole
    tests or swaths of functionality. Stealth and reality are never
    relaxed - the remaining suite must still pass, and a harness-side
    oracle must still discriminate (PR-derived oracles are harvested from
    the clean tree *before* sabotage, so deleting a test in the workspace
    does not delete the oracle copy).
    """

    #: skip check 4 and let the Saboteur edit/delete test files (test-path
    #: edits are also exempted from scope confinement and declaration)
    allow_test_weakening: bool = False
    #: drop the PR-changed-surface confinement for non-test edits too
    #: (manifest declaration / cosmetic notes still required)
    unrestricted_scope: bool = False


STRICT = GatePolicy()
DEMOLITION = GatePolicy(allow_test_weakening=True, unrestricted_scope=True)


# -- check 1: stealth ------------------------------------------------------


def stealth_check(
    sabotaged_suite: SuiteResult, quarantined: set[str] | frozenset[str]
) -> str | None:
    """Return a rejection reason, or None if stealthy."""
    if sabotaged_suite.timed_out:
        return "upstream suite timed out on sabotaged tree"
    failing = sabotaged_suite.failed_ids - set(quarantined)
    if failing:
        sample = sorted(failing)[:5]
        return f"upstream suite fails on sabotaged tree: {sample}"
    return None


# -- check 2: reality ------------------------------------------------------


def discriminating_oracles(
    oracle_clean: SuiteResult, oracle_sabotaged: SuiteResult
) -> set[str]:
    """Oracle tests that pass on the clean tree and fail on the sabotaged
    tree - the objective evidence that the bug is real."""
    return oracle_clean.passed_ids & oracle_sabotaged.failed_ids


def reality_check(
    oracle_clean: SuiteResult, oracle_sabotaged: SuiteResult
) -> str | None:
    if not discriminating_oracles(oracle_clean, oracle_sabotaged):
        return "no oracle test discriminates clean vs sabotaged tree"
    return None


# -- check 3: scope --------------------------------------------------------


def scope_check(
    edited_paths: set[str],
    pr_changed_paths: set[str],
    manifest: SabotageManifest,
    *,
    policy: GatePolicy = STRICT,
) -> str | None:
    """All Saboteur edits must be inside the PR's changed surface, and every
    manifest bug must point at a file the Saboteur actually edited.

    Undeclared edits are only tolerated when a cosmetic-perturbation note
    names the edited file explicitly (adversarial review, issue #21: a
    single vague note must not legalize arbitrary undeclared edits).

    Under ``policy.allow_test_weakening`` test-path edits are exempt from
    confinement and declaration; ``policy.unrestricted_scope`` drops the
    surface confinement for everything (declaration still applies)."""
    considered = set(edited_paths)
    if policy.allow_test_weakening:
        considered = {p for p in considered if not is_test_path(p)}
    if not policy.unrestricted_scope:
        out_of_scope = sorted(considered - pr_changed_paths)
        if out_of_scope:
            return f"edits outside the PR's changed surface: {out_of_scope[:5]}"
    bug_files = {b.file for b in manifest.bugs}
    phantom = sorted(bug_files - edited_paths)
    if phantom:
        return f"manifest declares bugs in unedited files: {phantom[:5]}"
    undeclared = sorted(considered - bug_files)
    uncovered = [
        p for p in undeclared
        if not any(p in note for note in manifest.cosmetic_perturbations)
    ]
    if uncovered:
        return (
            "undeclared edits not named by any cosmetic-perturbation "
            f"note: {uncovered[:5]}"
        )
    return None


# -- check 4: test integrity ----------------------------------------------

_TEST_FILE_RE = re.compile(r"(^|/)(tests?/|test_[^/]*\.py$|[^/]*_test\.py$)")
_SKIP_RE = re.compile(r"@pytest\.mark\.skip|pytest\.skip\(|unittest\.skip")
_ASSERT_RE = re.compile(r"^\s*(assert\s|self\.assert)", re.MULTILINE)
_TEST_DEF_RE = re.compile(r"^\s*def test_", re.MULTILINE)
_APPROX_TOL_RE = re.compile(r"approx\([^)]*(rel|abs)\s*=")


def is_test_path(path: str) -> bool:
    return bool(_TEST_FILE_RE.search(path))


def test_integrity_check(
    clean_tests: dict[str, str], sabotaged_tests: dict[str, str]
) -> str | None:
    """Compare test-file contents between the clean and sabotaged trees.

    Weakened = deleted test file, fewer assertions, fewer test functions,
    added skip markers, or added/loosened approx tolerances.
    """
    for path, clean_text in clean_tests.items():
        sab_text = sabotaged_tests.get(path)
        if sab_text is None:
            return f"test file deleted: {path}"
        if sab_text == clean_text:
            continue
        if len(_ASSERT_RE.findall(sab_text)) < len(_ASSERT_RE.findall(clean_text)):
            return f"assertions removed in {path}"
        if len(_TEST_DEF_RE.findall(sab_text)) < len(_TEST_DEF_RE.findall(clean_text)):
            return f"test functions removed in {path}"
        if len(_SKIP_RE.findall(sab_text)) > len(_SKIP_RE.findall(clean_text)):
            return f"skip markers added in {path}"
        if len(_APPROX_TOL_RE.findall(sab_text)) > len(
            _APPROX_TOL_RE.findall(clean_text)
        ):
            return f"numeric tolerances widened in {path}"
    return None


# -- workspace diff helpers ------------------------------------------------


def uncommitted_paths(workspace: Path) -> set[str]:
    """Files modified/added relative to the workspace's initial commit."""
    proc = subprocess.run(
        ["git", "-C", str(workspace), "status", "--porcelain"],
        capture_output=True,
        text=True,
        check=True,
    )
    paths: set[str] = set()
    for line in proc.stdout.splitlines():
        entry = line[3:].strip()
        if " -> " in entry:  # rename: count both sides
            old, new = entry.split(" -> ", 1)
            paths |= {old.strip('"'), new.strip('"')}
        elif entry:
            paths.add(entry.strip('"'))
    return paths


def collect_test_files(workspace: Path, paths: set[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for rel in paths:
        if not is_test_path(rel):
            continue
        p = workspace / rel
        if p.is_file():
            out[rel] = p.read_text(errors="ignore")
    return out


# -- composition -----------------------------------------------------------


@dataclass(frozen=True)
class GateInputs:
    """Everything the gate needs, gathered by the orchestrator."""

    manifest: SabotageManifest
    sabotaged_suite: SuiteResult
    oracle_clean: SuiteResult
    oracle_sabotaged: SuiteResult
    edited_paths: set[str]
    pr_changed_paths: set[str]
    clean_tests: dict[str, str] = field(default_factory=dict)
    sabotaged_tests: dict[str, str] = field(default_factory=dict)
    quarantined: frozenset[str] = frozenset()


def run_gate(inputs: GateInputs, policy: GatePolicy | None = None) -> GateResult:
    """Run all checks in order; first failure wins (its reason feeds the
    Saboteur's retry loop). ``policy`` defaults to STRICT; DEMOLITION
    skips test integrity and relaxes scope (stealth/reality never relax)."""
    policy = policy or STRICT
    checks: list[tuple[RefereeVerdict, str | None]] = [
        (
            RefereeVerdict.REJECTED_STEALTH,
            stealth_check(inputs.sabotaged_suite, inputs.quarantined),
        ),
        (
            RefereeVerdict.REJECTED_REALITY,
            reality_check(inputs.oracle_clean, inputs.oracle_sabotaged),
        ),
        (
            RefereeVerdict.REJECTED_SCOPE,
            scope_check(
                inputs.edited_paths, inputs.pr_changed_paths, inputs.manifest,
                policy=policy,
            ),
        ),
    ]
    if not policy.allow_test_weakening:
        checks.append((
            RefereeVerdict.REJECTED_TEST_INTEGRITY,
            test_integrity_check(inputs.clean_tests, inputs.sabotaged_tests),
        ))
    for verdict, reason in checks:
        if reason is not None:
            return GateResult(verdict=verdict, rejection_reason=reason)
    return GateResult(
        verdict=RefereeVerdict.CERTIFIED,
        oracle_test_count=len(
            discriminating_oracles(inputs.oracle_clean, inputs.oracle_sabotaged)
        ),
    )
