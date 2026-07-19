"""Post-window instance disclosure automation.

Ref: docs/07-scoring-and-ratings.md and issue #26.

Invariant #6 (docs/11-threat-model.md): instance *hashes* are published at
batch time; instance *contents* (provenance) only after the eval window
closes. This module automates the second half:

1. ``record_window`` registers when a batch's eval window closes.
2. ``due_batches`` lists batches whose window has closed but which have not
   yet been disclosed.
3. ``disclose_batch`` verifies every private provenance record against the
   hash published in the batch's leaderboard artifact (tamper evidence),
   then writes a public ``disclosure.json`` next to the leaderboard.

The registry is a plain JSON file - append-friendly, diffable, auditable.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from puppy_bench.config import settings
from puppy_bench.models import Provenance

REGISTRY_FILE = "eval_windows.json"
DISCLOSURE_FILE = "disclosure.json"


class DisclosureError(RuntimeError):
    pass


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _as_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _registry_path(data_dir: Path | None = None) -> Path:
    return (data_dir or settings.data_dir) / REGISTRY_FILE


def load_registry(data_dir: Path | None = None) -> dict[str, dict]:
    path = _registry_path(data_dir)
    if not path.exists():
        return {}
    return json.loads(path.read_text())


def _save_registry(registry: dict[str, dict], data_dir: Path | None = None) -> None:
    path = _registry_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(registry, indent=2, sort_keys=True))


def record_window(
    batch_id: str, closes_at: datetime, *, data_dir: Path | None = None
) -> None:
    """Register (or update) when a batch's eval window closes."""
    registry = load_registry(data_dir)
    entry = registry.setdefault(batch_id, {})
    entry["closes_at"] = _as_utc(closes_at).isoformat()
    entry.setdefault("disclosed_at", None)
    _save_registry(registry, data_dir)


def due_batches(
    now: datetime | None = None, *, data_dir: Path | None = None
) -> list[str]:
    """Batches whose window has closed and which are not yet disclosed."""
    now = _as_utc(now or _utcnow())
    due = [
        batch_id
        for batch_id, entry in load_registry(data_dir).items()
        if entry.get("disclosed_at") is None
        and datetime.fromisoformat(entry["closes_at"]) <= now
    ]
    return sorted(due)


def disclose_batch(
    batch_id: str,
    *,
    now: datetime | None = None,
    data_dir: Path | None = None,
    leaderboards_dir: Path | None = None,
) -> Path:
    """Verify provenance hashes and publish the batch's disclosure.json."""
    now = _as_utc(now or _utcnow())
    data_dir = data_dir or settings.data_dir
    registry = load_registry(data_dir)
    entry = registry.get(batch_id)
    if entry is None:
        raise DisclosureError(f"no eval window recorded for batch {batch_id}")
    if datetime.fromisoformat(entry["closes_at"]) > now:
        raise DisclosureError(
            f"eval window for batch {batch_id} is still open "
            f"(closes {entry['closes_at']})"
        )

    batch_dir = (leaderboards_dir or data_dir / "leaderboards") / batch_id
    leaderboard_path = batch_dir / "leaderboard.json"
    if not leaderboard_path.exists():
        raise DisclosureError(f"no leaderboard artifact for batch {batch_id}")
    published_hashes: dict[str, str] = json.loads(leaderboard_path.read_text())[
        "instance_hashes"
    ]

    provenance_dir = data_dir / "provenance"
    instances: dict[str, dict] = {}
    for instance_id, published_hash in sorted(published_hashes.items()):
        record = provenance_dir / f"{instance_id}.json"
        if not record.exists():
            raise DisclosureError(f"missing provenance record for {instance_id}")
        provenance = Provenance.model_validate_json(record.read_text())
        if provenance.hash() != published_hash:
            raise DisclosureError(
                f"provenance hash mismatch for {instance_id}: "
                "published hash does not match private record (tampering?)"
            )
        instances[instance_id] = {
            "repo": provenance.repo,
            "pr_number": provenance.pr_number,
            "issue_numbers": provenance.issue_numbers,
            "base_sha": provenance.base_sha,
            "head_sha": provenance.head_sha,
            "provenance_hash": published_hash,
        }

    disclosure_path = batch_dir / DISCLOSURE_FILE
    disclosure_path.write_text(
        json.dumps(
            {
                "batch_id": batch_id,
                "disclosed_at": now.isoformat(),
                "instances": instances,
            },
            indent=2,
        )
    )
    entry["disclosed_at"] = now.isoformat()
    _save_registry(registry, data_dir)
    return disclosure_path


def disclose_due(
    now: datetime | None = None,
    *,
    data_dir: Path | None = None,
    leaderboards_dir: Path | None = None,
) -> list[Path]:
    """Disclose every batch whose window has closed. Returns written paths."""
    return [
        disclose_batch(
            batch_id, now=now, data_dir=data_dir, leaderboards_dir=leaderboards_dir
        )
        for batch_id in due_batches(now, data_dir=data_dir)
    ]
