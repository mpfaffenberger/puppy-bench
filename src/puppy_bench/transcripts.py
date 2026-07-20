"""Harness-side transcript store for agent output.

Every sabotage attempt and every solve run produces stdout/stderr worth
keeping: rejected-attempt post-mortems, solver behavior analysis, and
"why did this cost $4" archaeology. The LLM proxy captures model
requests/responses in Logfire; this captures what the HARNESS printed -
tool calls, test runs, agent chatter - which is a different (and often
more readable) signal.

Layout (under ``settings.data_dir`` - never inside a workspace, where a
transcript would leak benchmark internals to the next phase's agent):

    transcripts/<instance_id>/sabotage--<model>--attempt-N.log
    transcripts/<instance_id>/solve--<solver_id>.log
"""

from __future__ import annotations

from pathlib import Path

from puppy_bench.config import settings

#: per-stream cap; transcripts are diagnostics, not archives
MAX_STREAM_CHARS = 400_000


def transcript_dir(instance_id: str) -> Path:
    d = settings.data_dir / "transcripts" / instance_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def _clean(name: str) -> str:
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in name)


def save_transcript(
    instance_id: str,
    phase: str,
    name: str,
    *,
    stdout: str = "",
    stderr: str = "",
) -> Path:
    """Persist one agent run's output. Returns the log path."""
    path = transcript_dir(instance_id) / f"{_clean(phase)}--{_clean(name)}.log"
    parts = []
    if stdout:
        parts.append("===== stdout =====\n" + stdout[-MAX_STREAM_CHARS:])
    if stderr:
        parts.append("===== stderr =====\n" + stderr[-MAX_STREAM_CHARS:])
    path.write_text("\n\n".join(parts) if parts else "(no output captured)\n")
    return path
