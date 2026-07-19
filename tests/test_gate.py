"""Referee gate checks incl. the issue-#21 scope tightening (<- #8)."""

from conftest import git, make_manifest
from puppy_bench.models import RefereeVerdict
from puppy_bench.referee.gate import (
    GateInputs,
    collect_test_files,
    is_test_path,
    reality_check,
    run_gate,
    scope_check,
    stealth_check,
    uncommitted_paths,
)
from puppy_bench.referee.gate import test_integrity_check as integrity_check  # noqa: E501
from puppy_bench.sandbox.test_runner import SuiteResult, TestRecord


def suite(passing=(), failing=(), timed_out=False):
    records = [TestRecord(t, True) for t in passing]
    records += [TestRecord(t, False) for t in failing]
    return SuiteResult(records=records, timed_out=timed_out)


# -- stealth ---------------------------------------------------------------

def test_stealth_passes_when_only_quarantined_fail():
    assert stealth_check(suite(["a"], ["flaky"]), {"flaky"}) is None


def test_stealth_rejects_failures_and_timeouts():
    assert "fails" in stealth_check(suite(["a"], ["b"]), set())
    assert "timed out" in stealth_check(suite(timed_out=True), set())


# -- reality ---------------------------------------------------------------

def test_reality_needs_a_discriminating_oracle():
    assert reality_check(suite(["o1"]), suite([], ["o1"])) is None  # discriminates
    assert reality_check(suite(["o1"]), suite(["o1"])) is not None  # passes both
    assert reality_check(suite([], ["o1"]), suite([], ["o1"])) is not None  # broken oracle


# -- scope (with #21 tightening) -------------------------------------------

def test_scope_happy_path():
    manifest = make_manifest()
    assert scope_check({"pkg/core.py"}, {"pkg/core.py", "docs/x.md"}, manifest) is None


def test_scope_rejects_out_of_surface_edits():
    manifest = make_manifest()
    reason = scope_check({"pkg/core.py", "random.py"}, {"pkg/core.py"}, manifest)
    assert "outside" in reason


def test_scope_rejects_phantom_manifest_bugs():
    manifest = make_manifest(file="pkg/untouched.py")
    reason = scope_check({"pkg/core.py"}, {"pkg/core.py", "pkg/untouched.py"}, manifest)
    assert "unedited" in reason


def test_scope_vague_cosmetic_note_no_longer_legalizes_everything():
    """Adversarial review 5.3: one bogus note must not cover arbitrary edits."""
    manifest = make_manifest(cosmetic=["renamed some vars"])
    surface = {"pkg/core.py", "pkg/other.py"}
    reason = scope_check(surface, surface, manifest)
    assert reason is not None and "pkg/other.py" in reason


def test_scope_cosmetic_note_naming_the_file_is_accepted():
    manifest = make_manifest(cosmetic=["renamed local vars in pkg/other.py"])
    surface = {"pkg/core.py", "pkg/other.py"}
    assert scope_check(surface, surface, manifest) is None


# -- test integrity --------------------------------------------------------

BASE_TEST = "def test_a():\n    assert f(1) == 2\n\ndef test_b():\n    assert f(2) == 3\n"


def test_integrity_ok_when_untouched_or_strengthened():
    assert integrity_check({"tests/t.py": BASE_TEST}, {"tests/t.py": BASE_TEST}) is None
    stronger = BASE_TEST + "\ndef test_c():\n    assert f(3) == 4\n"
    assert integrity_check({"tests/t.py": BASE_TEST}, {"tests/t.py": stronger}) is None


def test_integrity_catches_weakening():
    deleted = integrity_check({"tests/t.py": BASE_TEST}, {})
    fewer_asserts = integrity_check(
        {"tests/t.py": BASE_TEST},
        {"tests/t.py": "def test_a():\n    pass\n\ndef test_b():\n    assert f(2) == 3\n"},
    )
    skipped = integrity_check(
        {"tests/t.py": BASE_TEST},
        {"tests/t.py": "import pytest\n@pytest.mark.skip\n" + BASE_TEST},
    )
    assert "deleted" in deleted
    assert "assertions removed" in fewer_asserts
    assert "skip markers" in skipped


def test_is_test_path():
    assert is_test_path("tests/test_x.py")
    assert is_test_path("pkg/x_test.py")
    assert not is_test_path("pkg/core.py")


# -- composition + git helpers ---------------------------------------------

def make_inputs(**overrides) -> GateInputs:
    defaults = dict(
        manifest=make_manifest(),
        sabotaged_suite=suite(["u1"]),
        oracle_clean=suite(["o1"]),
        oracle_sabotaged=suite([], ["o1"]),
        edited_paths={"pkg/core.py"},
        pr_changed_paths={"pkg/core.py"},
    )
    defaults.update(overrides)
    return GateInputs(**defaults)


def test_run_gate_certifies_and_counts_oracles():
    result = run_gate(make_inputs())
    assert result.certified
    assert result.oracle_test_count == 1


def test_run_gate_first_failure_wins_in_order():
    stealth_fail = run_gate(make_inputs(sabotaged_suite=suite([], ["u1"])))
    assert stealth_fail.verdict is RefereeVerdict.REJECTED_STEALTH
    reality_fail = run_gate(make_inputs(oracle_sabotaged=suite(["o1"])))
    assert reality_fail.verdict is RefereeVerdict.REJECTED_REALITY
    scope_fail = run_gate(make_inputs(edited_paths={"pkg/core.py", "evil.py"}))
    assert scope_fail.verdict is RefereeVerdict.REJECTED_SCOPE


def test_uncommitted_paths_and_collect_test_files(workspace):
    (workspace / "tests" / "test_core.py").write_text("def test_x():\n    assert True\n")
    (workspace / "new.py").write_text("q = 1\n")
    paths = uncommitted_paths(workspace)
    assert {"pkg/core.py", "tests/test_core.py", "new.py"} <= paths
    tests = collect_test_files(workspace, paths)
    assert list(tests) == ["tests/test_core.py"]
    git(workspace, "status")  # repo still healthy
