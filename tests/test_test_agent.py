"""Tool-using test-agent report contract tests."""

import pytest

from puppy_bench.sourcing.test_agent import _extract_report


def test_extracts_report_from_fenced_or_prefixed_output():
    report = _extract_report(
        'done\n{"outcome":"passed","test_command":"pytest -q",'
        '"install_commands":[],"tests_passed":12,"tests_failed":0,'
        '"diagnosis":"green"}\n'
    )
    assert report.outcome == "passed"
    assert report.tests_passed == 12


def test_rejects_output_without_json():
    with pytest.raises(ValueError):
        _extract_report("looks good to me")
