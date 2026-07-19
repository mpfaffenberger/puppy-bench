"""Snapshot correctness: git strip/reinit + diff application (issue #20 <- #4)."""


import pytest

from conftest import git, init_repo
from puppy_bench.sourcing.snapshot import (
    SnapshotError,
    apply_diff_uncommitted,
    strip_and_reinit,
)


def test_strip_and_reinit_erases_history(tmp_path):
    repo = init_repo(tmp_path / "r", {"a.py": "x = 1\n"})
    git(repo, "commit", "--allow-empty", "-q", "-m", "second", "--no-verify")
    strip_and_reinit(repo)
    log = git(repo, "log", "--oneline")
    assert len(log.strip().splitlines()) == 1  # single pristine commit
    assert "second" not in log
    remotes = git(repo, "remote")
    assert remotes.strip() == ""


def test_strip_and_reinit_preserves_tree(tmp_path):
    repo = init_repo(tmp_path / "r", {"a.py": "x = 1\n", "d/b.py": "y = 2\n"})
    strip_and_reinit(repo)
    assert (repo / "a.py").read_text() == "x = 1\n"
    assert (repo / "d" / "b.py").read_text() == "y = 2\n"
    status = git(repo, "status", "--porcelain")
    assert status.strip() == ""  # everything committed


def test_apply_diff_uncommitted(tmp_path):
    source = init_repo(tmp_path / "src", {"a.py": "x = 1\n"})
    (source / "a.py").write_text("x = 2\n")
    diff = git(source, "diff")
    target = init_repo(tmp_path / "dst", {"a.py": "x = 1\n"})
    apply_diff_uncommitted(target, diff)
    assert (target / "a.py").read_text() == "x = 2\n"
    status = git(target, "status", "--porcelain")
    assert status.strip() != ""  # uncommitted, as the Solver must see it


def test_apply_diff_rejects_nonapplicable(tmp_path):
    target = init_repo(tmp_path / "dst", {"a.py": "completely different\n"})
    bogus = """--- a/a.py
+++ b/a.py
@@ -1 +1 @@
-x = 1
+x = 2
"""
    with pytest.raises(SnapshotError):
        apply_diff_uncommitted(target, bogus)


def test_merge_base_semantics(tmp_path):
    """The reconstruction target is merge-base(base, head): the commit the
    PR author branched from, not the moved-on base tip."""
    repo = init_repo(tmp_path / "r", {"a.py": "x = 1\n"})
    fork = git(repo, "rev-parse", "HEAD").strip()
    git(repo, "checkout", "-q", "-b", "pr")
    (repo / "a.py").write_text("x = 2\n")
    git(repo, "commit", "-aqm", "pr work", "--no-verify")
    head = git(repo, "rev-parse", "HEAD").strip()
    git(repo, "checkout", "-q", "-")
    (repo / "other.py").write_text("z = 3\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base moved on", "--no-verify")
    base = git(repo, "rev-parse", "HEAD").strip()
    merge_base = git(repo, "merge-base", base, head).strip()
    assert merge_base == fork
