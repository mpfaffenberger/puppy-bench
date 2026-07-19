"""Public leaderboard site + post-window disclosure (issue #26)."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from conftest import make_result
from puppy_bench.models import Provenance
from puppy_bench.publish.disclosure import (
    DisclosureError,
    disclose_batch,
    disclose_due,
    due_batches,
    record_window,
)
from puppy_bench.publish.site import build_site
from puppy_bench.scoring.leaderboard import write_artifacts
from puppy_bench.scoring.ratings import RatingBook

NOW = datetime(2025, 6, 1, tzinfo=UTC)
BATCH = "batch-001"


@pytest.fixture
def provenance() -> Provenance:
    return Provenance(
        repo="octo/demo",
        pr_number=42,
        issue_numbers=[7],
        base_sha="a" * 40,
        head_sha="b" * 40,
        mined_at=NOW - timedelta(days=45),
    )


@pytest.fixture
def data_dir(tmp_path: Path, provenance: Provenance) -> Path:
    """Data dir with one batch's leaderboard artifact + provenance record."""
    results = [
        make_result("m1", solver_id="s1", instance_id="pb-i1", won=True),
        make_result("m2", solver_id="s2", instance_id="pb-i1", won=False),
    ]
    book = RatingBook(tmp_path / "ratings.json")
    write_artifacts(
        BATCH,
        results,
        book,
        instance_hashes={"pb-i1": provenance.hash()},
        out_dir=tmp_path / "leaderboards",
    )
    prov_dir = tmp_path / "provenance"
    prov_dir.mkdir()
    (prov_dir / "pb-i1.json").write_text(provenance.model_dump_json())
    return tmp_path


# -- eval-window registry -------------------------------------------------


def test_window_not_due_before_close(data_dir: Path):
    record_window(BATCH, NOW + timedelta(days=7), data_dir=data_dir)
    assert due_batches(NOW, data_dir=data_dir) == []
    assert due_batches(NOW + timedelta(days=8), data_dir=data_dir) == [BATCH]


def test_disclosing_an_open_window_is_refused(data_dir: Path):
    record_window(BATCH, NOW + timedelta(days=7), data_dir=data_dir)
    with pytest.raises(DisclosureError, match="still open"):
        disclose_batch(BATCH, now=NOW, data_dir=data_dir)


def test_disclosing_an_unregistered_batch_is_refused(data_dir: Path):
    with pytest.raises(DisclosureError, match="no eval window"):
        disclose_batch(BATCH, now=NOW, data_dir=data_dir)


# -- disclosure -----------------------------------------------------------


def test_disclose_publishes_provenance_and_marks_registry(data_dir: Path):
    record_window(BATCH, NOW - timedelta(days=1), data_dir=data_dir)
    path = disclose_batch(BATCH, now=NOW, data_dir=data_dir)
    import json

    payload = json.loads(path.read_text())
    assert payload["batch_id"] == BATCH
    assert payload["instances"]["pb-i1"]["repo"] == "octo/demo"
    assert payload["instances"]["pb-i1"]["pr_number"] == 42
    # once disclosed, no longer due
    assert due_batches(NOW, data_dir=data_dir) == []


def test_disclose_detects_hash_tampering(data_dir: Path, provenance: Provenance):
    tampered = provenance.model_copy(update={"pr_number": 999})
    (data_dir / "provenance" / "pb-i1.json").write_text(tampered.model_dump_json())
    record_window(BATCH, NOW - timedelta(days=1), data_dir=data_dir)
    with pytest.raises(DisclosureError, match="hash mismatch"):
        disclose_batch(BATCH, now=NOW, data_dir=data_dir)


def test_disclose_refuses_missing_provenance_record(data_dir: Path):
    (data_dir / "provenance" / "pb-i1.json").unlink()
    record_window(BATCH, NOW - timedelta(days=1), data_dir=data_dir)
    with pytest.raises(DisclosureError, match="missing provenance"):
        disclose_batch(BATCH, now=NOW, data_dir=data_dir)


def test_disclose_due_sweeps_all_closed_windows(data_dir: Path):
    record_window(BATCH, NOW - timedelta(days=1), data_dir=data_dir)
    paths = disclose_due(NOW, data_dir=data_dir)
    assert [p.parent.name for p in paths] == [BATCH]
    assert disclose_due(NOW, data_dir=data_dir) == []  # idempotent


# -- static site ----------------------------------------------------------


def test_site_shows_hashes_only_while_window_open(data_dir: Path, tmp_path: Path):
    out = build_site(data_dir / "leaderboards", tmp_path / "site")
    index = (out / "index.html").read_text()
    page = (out / BATCH / "index.html").read_text()
    assert BATCH in index and "hashes only" in index
    assert "s1" in page and "Instances (hashes only)" in page
    assert "octo/demo" not in page  # provenance must not leak early


def test_site_shows_provenance_after_disclosure(data_dir: Path, tmp_path: Path):
    record_window(BATCH, NOW - timedelta(days=1), data_dir=data_dir)
    disclose_batch(BATCH, now=NOW, data_dir=data_dir)
    out = build_site(data_dir / "leaderboards", tmp_path / "site")
    page = (out / BATCH / "index.html").read_text()
    assert "octo/demo" in page and "disclosed" in page
    assert "disclosed" in (out / "index.html").read_text()


def test_site_with_no_batches_still_builds(tmp_path: Path):
    out = build_site(tmp_path / "nowhere", tmp_path / "site")
    assert "no batches yet" in (out / "index.html").read_text()
