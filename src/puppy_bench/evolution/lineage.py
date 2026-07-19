"""Saboteur lineage repository.

Ref: docs/08-self-modification.md and issue #16.

The Saboteur's prompt (agents/saboteur.json), playbook, and helper code live
in a dedicated git repo, separate from puppy-bench's own repo. One commit per
applied self-mod, tagged ``gen-N``. Rollback = checkout. Each generation is a
distinct rated player (scoring/ratings.py).
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from puppy_bench.config import settings
from puppy_bench.models import SaboteurGeneration


class LineageError(RuntimeError):
    pass


def _git(repo: Path, *args: str, check: bool = True,
         input_text: str | None = None) -> subprocess.CompletedProcess:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, input=input_text,
    )
    if check and proc.returncode != 0:
        raise LineageError(f"git {' '.join(args)}: {proc.stderr.strip()}")
    return proc


class LineageRepo:
    """Harness-owned wrapper over the lineage git repo. The Saboteur reads it
    (self-awareness during reflection); only the harness writes."""

    def __init__(self, path: Path | None = None):
        self.path = path or settings.lineage_repo_dir

    # -- setup ------------------------------------------------------------
    def init_gen0(self, seed_agent_json: Path, seed_playbook: str = "") -> SaboteurGeneration:
        """Create the repo with the seed prompt/playbook as generation 0."""
        if (self.path / ".git").exists():
            raise LineageError(f"lineage repo already exists at {self.path}")
        (self.path / "agents").mkdir(parents=True, exist_ok=True)
        (self.path / "playbook").mkdir(parents=True, exist_ok=True)
        (self.path / "helpers").mkdir(parents=True, exist_ok=True)
        shutil.copy(seed_agent_json, self.path / "agents" / "saboteur.json")
        (self.path / "playbook" / "NOTES.md").write_text(
            seed_playbook or "# Saboteur playbook\n\n(learned strategy notes accrue here)\n"
        )
        (self.path / "helpers" / ".gitkeep").write_text("")
        _git(self.path, "init", "-q")
        _git(self.path, "config", "user.email", "bench@puppy.invalid")
        _git(self.path, "config", "user.name", "puppy-bench")
        _git(self.path, "add", "-A")
        _git(self.path, "-c", "commit.gpgsign=false", "commit", "-q",
             "-m", "gen-0: seed prompt + playbook", "--no-verify")
        _git(self.path, "tag", "gen-0")
        return self._generation_model(0, parent=None, budget_spent=0)

    # -- self-mod application ---------------------------------------------
    def apply_generation(
        self, diff_text: str, *, generation: int, budget_spent: int, message: str
    ) -> SaboteurGeneration:
        """Apply a validated self-mod diff and tag the new generation.

        Callers MUST run the guardrail pipeline first
        (evolution/guardrails.py) - this method only does git mechanics.
        """
        proc = _git(self.path, "apply", "--whitespace=nowarn", "-",
                    check=False, input_text=diff_text)
        if proc.returncode != 0:
            raise LineageError(f"self-mod diff does not apply: {proc.stderr.strip()}")
        _git(self.path, "add", "-A")
        _git(self.path, "-c", "commit.gpgsign=false", "commit", "-q",
             "-m", f"gen-{generation}: {message}", "--no-verify")
        _git(self.path, "tag", f"gen-{generation}")
        return self._generation_model(
            generation, parent=generation - 1, budget_spent=budget_spent
        )

    # -- inspection / rollback --------------------------------------------
    def head_sha(self) -> str:
        return _git(self.path, "rev-parse", "HEAD").stdout.strip()

    def generations(self) -> list[int]:
        out = _git(self.path, "tag", "--list", "gen-*").stdout.split()
        return sorted(int(t.removeprefix("gen-")) for t in out)

    def current_generation(self) -> int:
        gens = self.generations()
        if not gens:
            raise LineageError("lineage repo has no generations")
        return gens[-1]

    def checkout(self, generation: int) -> None:
        """Rollback/kill switch: pin the working tree to any generation."""
        _git(self.path, "checkout", "-q", f"gen-{generation}")

    def agent_json_path(self) -> Path:
        return self.path / "agents" / "saboteur.json"

    def read_tree_summary(self) -> str:
        """What the Saboteur sees during reflection: its own files."""
        lines = []
        for p in sorted(self.path.rglob("*")):
            if p.is_file() and ".git" not in p.parts:
                lines.append(str(p.relative_to(self.path)))
        return "\n".join(lines)

    def _generation_model(
        self, generation: int, *, parent: int | None, budget_spent: int
    ) -> SaboteurGeneration:
        return SaboteurGeneration(
            generation=generation,
            lineage_commit_sha=self.head_sha(),
            parent_generation=parent,
            budget_spent_chars=budget_spent,
        )
