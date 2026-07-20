"""Tests for the harness-side transcript store."""

from pathlib import Path

import pytest

from puppy_bench.config import settings
from puppy_bench.transcripts import MAX_STREAM_CHARS, save_transcript


@pytest.fixture(autouse=True)
def scratch_data_dir(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path)


def test_saves_both_streams_with_markers():
    path = save_transcript("pb-1", "solve", "solver-x", stdout="out!", stderr="err!")
    text = path.read_text()
    assert "===== stdout =====" in text and "out!" in text
    assert "===== stderr =====" in text and "err!" in text
    assert path.name == "solve--solver-x.log"


def test_empty_output_still_writes_a_file():
    path = save_transcript("pb-1", "sabotage", "m--attempt-1")
    assert "no output captured" in path.read_text()


def test_truncates_to_stream_cap():
    path = save_transcript("pb-1", "solve", "s", stdout="x" * (MAX_STREAM_CHARS + 500))
    assert len(path.read_text()) <= MAX_STREAM_CHARS + 100  # marker overhead


def test_hostile_names_are_sanitized():
    path = save_transcript("pb-1", "solve", "../../etc/passwd", stdout="hi")
    assert path.parent.name == "pb-1"  # never escaped the instance dir
    assert "/" not in path.name
