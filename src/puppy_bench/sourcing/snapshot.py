"""Snapshot builder: merge-base workspace reconstruction.

Ref: docs/02-task-sourcing.md and issue #4.

Pipeline per candidate:
1. Clone the repo and compute ``git merge-base BASE PR_HEAD`` - the commit the
   PR author actually started from - and check it out.
2. Delete ``.git`` entirely (no remotes, reflog, or upstream history to leak
   provenance).
3. Fresh ``git init`` + initial commit of the pristine tree (Solver keeps
   normal git tooling without leaking anything).
4. Apply the PR diff as *uncommitted* changes.
5. Record provenance privately (hash only ever leaves the harness).

Leakage mitigations beyond this module: solve-phase network isolation
(sandbox), optional cosmetic perturbation (Saboteur), hashes-only publication
until the eval window closes (disclosure).
"""

from __future__ import annotations

import shutil
import subprocess
import uuid
from pathlib import Path

from puppy_bench.config import settings
from puppy_bench.models import CandidatePR, Provenance, TaskInstance


class SnapshotError(RuntimeError):
    pass


def _run(args: list[str], cwd: Path | None = None) -> str:
    proc = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise SnapshotError(f"{' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout.strip()


def _run_bytes(args: list[str], cwd: Path | None = None) -> bytes:
    """Byte-exact stdout: diffs must never be stripped or newline-translated
    (a stripped trailing context line corrupts hunk counts)."""
    proc = subprocess.run(args, cwd=cwd, capture_output=True)
    if proc.returncode != 0:
        stderr = proc.stderr.decode(errors="replace").strip()
        raise SnapshotError(f"{' '.join(args)} failed: {stderr}")
    return proc.stdout


def strip_and_reinit(workspace: Path) -> None:
    """Erase history and re-init with a single pristine commit."""
    git_dir = workspace / ".git"
    if git_dir.exists():
        shutil.rmtree(git_dir)
    _run(["git", "init", "-q"], cwd=workspace)
    # Deliberately unremarkable identity/message: the Solver WILL run
    # `git log`, and a branded author would fingerprint the benchmark.
    _run(["git", "-C", str(workspace), "config", "user.email", "dev@localhost"])
    _run(["git", "-C", str(workspace), "config", "user.name", "dev"])
    _run(["git", "add", "-A"], cwd=workspace)
    _run(
        ["git", "-c", "commit.gpgsign=false", "commit", "-q", "-m",
         "initial import", "--no-verify"],
        cwd=workspace,
    )


def apply_diff_uncommitted(workspace: Path, diff_text: str | bytes) -> None:
    """Apply a unified diff to the workspace as uncommitted changes."""
    data = diff_text.encode() if isinstance(diff_text, str) else diff_text
    proc = subprocess.run(
        ["git", "apply", "--whitespace=nowarn", "-"],
        cwd=workspace,
        input=data,
        capture_output=True,
    )
    if proc.returncode != 0:
        raise SnapshotError(
            f"git apply failed: {proc.stderr.decode(errors='replace').strip()}"
        )


class SnapshotBuilder:
    def __init__(self, work_root: Path | None = None):
        self.work_root = work_root or settings.data_dir / "snapshots"
        self.work_root.mkdir(parents=True, exist_ok=True)
        self._provenance_dir = settings.data_dir / "provenance"
        self._provenance_dir.mkdir(parents=True, exist_ok=True)

    def build(self, candidate: CandidatePR) -> TaskInstance:
        instance_id = f"pb-{uuid.uuid4().hex[:12]}"
        workspace = self.work_root / instance_id
        clone_dir = self.work_root / f"{instance_id}.clone"

        # 1. clone + merge-base checkout
        _run(
            [
                "git", "clone", "--quiet", "--filter=blob:none",
                f"https://github.com/{candidate.repo}.git", str(clone_dir),
            ]
        )
        try:
            _run(["git", "fetch", "-q", "origin", candidate.head_sha], cwd=clone_dir)
            merge_base = _run(
                ["git", "merge-base", candidate.base_sha, candidate.head_sha],
                cwd=clone_dir,
            )
            diff_text = _run_bytes(
                ["git", "diff", merge_base, candidate.head_sha], cwd=clone_dir
            )
            _run(["git", "checkout", "-q", merge_base], cwd=clone_dir)

            # 2-3. strip history, fresh init on a copied tree
            shutil.copytree(clone_dir, workspace, symlinks=True)
            strip_and_reinit(workspace)

            # 4. PR diff as uncommitted changes
            apply_diff_uncommitted(workspace, diff_text)
        finally:
            shutil.rmtree(clone_dir, ignore_errors=True)

        # 5. private provenance
        provenance = Provenance(
            repo=candidate.repo,
            pr_number=candidate.pr_number,
            issue_numbers=candidate.issue_numbers,
            base_sha=merge_base,
            head_sha=candidate.head_sha,
            mined_at=candidate.merged_at,
        )
        self._record_provenance(instance_id, provenance)

        return TaskInstance(
            instance_id=instance_id,
            issue_text="\n\n---\n\n".join(candidate.issue_texts),
            pr_description=f"# {candidate.title}\n\n{candidate.body}",
            provenance_hash=provenance.hash(),
            workspace_path=str(workspace),
        )

    def _record_provenance(self, instance_id: str, provenance: Provenance) -> None:
        """Harness-side only; never shipped into any container."""
        path = self._provenance_dir / f"{instance_id}.json"
        path.write_text(provenance.model_dump_json(indent=2))
        path.chmod(0o600)
