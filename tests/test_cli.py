"""CLI wiring: thin, but it must not rot (issue #1 scaffold hygiene)."""

from pathlib import Path

import pytest

from puppy_bench import __version__
from puppy_bench.cli import main


def test_version_flag(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert __version__ in capsys.readouterr().out


def test_command_is_required():
    with pytest.raises(SystemExit) as exc:
        main([])
    assert exc.value.code == 2


def test_solvers_lists_configs_with_anchor_marker(capsys, monkeypatch):
    from puppy_bench.config import settings

    monkeypatch.setattr(settings, "configs_dir", Path(__file__).parent.parent / "configs")
    assert main(["solvers"]) == 0
    out = capsys.readouterr().out
    assert "[anchor]" in out and "fidelity=" in out


def test_ledger_balance_and_audit(capsys, monkeypatch, tmp_path):
    from puppy_bench.config import settings

    monkeypatch.setattr(settings, "data_dir", tmp_path)
    assert main(["ledger"]) == 0
    assert "balance: 0" in capsys.readouterr().out
    assert main(["ledger", "--audit"]) == 0


def test_export_batch_delegates(capsys, monkeypatch, tmp_path):
    import puppy_bench.analysis.export as export_mod

    out_file = tmp_path / "b1.parquet"

    def fake_export(batch_id: str):
        assert batch_id == "b1"
        return out_file

    monkeypatch.setattr(export_mod, "export_batch", fake_export)
    assert main(["export-batch", "b1"]) == 0
    assert str(out_file) in capsys.readouterr().out


def test_close_window_and_disclose_flow(capsys, monkeypatch, tmp_path):
    from puppy_bench.config import settings

    monkeypatch.setattr(settings, "data_dir", tmp_path)
    assert main(["close-window", "b1", "2025-06-01T00:00:00"]) == 0
    assert "closes at 2025-06-01" in capsys.readouterr().out
    # window not yet closed at --now -> nothing due
    assert main(["disclose", "--now", "2025-05-01T00:00:00"]) == 0
    assert "no eval windows due" in capsys.readouterr().out


def test_publish_site_builds_to_out_dir(capsys, monkeypatch, tmp_path):
    from puppy_bench.config import settings

    monkeypatch.setattr(settings, "data_dir", tmp_path / "data")
    out = tmp_path / "public"
    assert main(["publish-site", "--out", str(out)]) == 0
    assert str(out) in capsys.readouterr().out
    assert (out / "index.html").exists()
