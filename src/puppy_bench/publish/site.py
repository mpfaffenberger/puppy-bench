"""Static leaderboard site generator.

Ref: docs/07-scoring-and-ratings.md and issue #26.

Consumes the JSON artifacts ``scoring/leaderboard.py`` already emits and
renders a plain-HTML site with zero runtime dependencies - host it on
GitHub Pages, S3, or a potato. One page per batch plus an index; disclosed
batches show full instance provenance, open ones show hashes only.
"""

from __future__ import annotations

import json
from html import escape
from pathlib import Path

from puppy_bench.config import settings
from puppy_bench.publish.disclosure import DISCLOSURE_FILE

_STYLE = """\
body { font-family: system-ui, sans-serif; margin: 2rem auto; max-width: 72rem;
       padding: 0 1rem; color: #222; }
table { border-collapse: collapse; margin: 1rem 0; width: 100%; }
th, td { border: 1px solid #ccc; padding: 0.4rem 0.6rem; text-align: left;
         font-variant-numeric: tabular-nums; }
th { background: #f4f4f4; }
code { background: #f4f4f4; padding: 0.1rem 0.3rem; border-radius: 3px; }
.note { color: #666; font-style: italic; }
"""


def _page(title: str, body: str) -> str:
    return (
        "<!doctype html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
        f"<title>{escape(title)}</title>\n<style>\n{_STYLE}</style>\n</head>\n"
        f"<body>\n<h1>{escape(title)}</h1>\n{body}\n</body>\n</html>\n"
    )


def _cell(value: object) -> str:
    if isinstance(value, dict):
        value = ", ".join(f"{k}: {v}" for k, v in value.items()) or "-"
    return escape("-" if value is None else str(value))


def _table(rows: list[dict], columns: list[str]) -> str:
    if not rows:
        return "<p class=\"note\">no rated matches</p>"
    head = "".join(f"<th>{escape(c)}</th>" for c in columns)
    body = "".join(
        "<tr>" + "".join(f"<td>{_cell(row.get(c))}</td>" for c in columns) + "</tr>"
        for row in rows
    )
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


_SOLVER_COLS = [
    "solver_id", "rating", "rating_mu", "rating_sigma", "matches", "resolve_rate",
    "detection_rate", "regression_rate", "mean_cost_usd", "mean_wall_clock_s",
    "telemetry_fidelity",
]
_SABO_COLS = [
    "generation", "rating", "rating_mu", "rating_sigma", "matches", "stump_rate",
    "stump_rate_by_class", "referee_rejection_rate",
]


def _instances_section(payload: dict, disclosure: dict | None) -> str:
    if disclosure:
        rows = [
            {"instance_id": iid, **info}
            for iid, info in sorted(disclosure["instances"].items())
        ]
        cols = ["instance_id", "repo", "pr_number", "issue_numbers",
                "base_sha", "head_sha", "provenance_hash"]
        when = escape(disclosure["disclosed_at"])
        return (
            f"<h2>Instances (disclosed {when})</h2>\n" + _table(rows, cols)
        )
    rows = [
        {"instance_id": iid, "provenance_hash": h}
        for iid, h in sorted(payload.get("instance_hashes", {}).items())
    ]
    return (
        "<h2>Instances (hashes only)</h2>\n"
        "<p class=\"note\">Eval window still open - contents are disclosed "
        "after it closes.</p>\n" + _table(rows, ["instance_id", "provenance_hash"])
    )


def render_batch_page(payload: dict, disclosure: dict | None) -> str:
    body = (
        "<p><a href=\"../index.html\">&larr; all batches</a></p>\n"
        "<h2>Solvers</h2>\n" + _table(payload["solvers"], _SOLVER_COLS) + "\n"
        "<h2>Saboteur generations</h2>\n"
        + _table(payload["saboteur_generations"], _SABO_COLS) + "\n"
        + _instances_section(payload, disclosure)
    )
    return _page(f"puppy-bench - batch {payload['batch_id']}", body)


def render_index(batches: list[dict]) -> str:
    rows = [
        {
            "batch": f'<a href="{escape(b["batch_id"])}/index.html">'
                     f'{escape(b["batch_id"])}</a>',
            "solvers": len(b["payload"]["solvers"]),
            "instances": len(b["payload"].get("instance_hashes", {})),
            "status": "disclosed" if b["disclosure"] else "hashes only",
        }
        for b in batches
    ]
    # the batch cell is pre-escaped HTML; build the table manually
    head = "".join(f"<th>{c}</th>" for c in ("batch", "solvers", "instances", "status"))
    body_rows = "".join(
        f"<tr><td>{r['batch']}</td><td>{r['solvers']}</td>"
        f"<td>{r['instances']}</td><td>{r['status']}</td></tr>"
        for r in rows
    )
    table = (
        f"<table><thead><tr>{head}</tr></thead><tbody>{body_rows}</tbody></table>"
        if rows else "<p class=\"note\">no batches yet</p>"
    )
    return _page("puppy-bench leaderboards", table)


def build_site(
    leaderboards_dir: Path | None = None, out_dir: Path | None = None
) -> Path:
    """Render every batch's leaderboard into a static site. Returns out_dir."""
    leaderboards_dir = leaderboards_dir or settings.data_dir / "leaderboards"
    out_dir = out_dir or settings.data_dir / "site"
    out_dir.mkdir(parents=True, exist_ok=True)

    batches: list[dict] = []
    if leaderboards_dir.is_dir():
        for board in sorted(leaderboards_dir.glob("*/leaderboard.json"), reverse=True):
            payload = json.loads(board.read_text())
            disclosure_path = board.parent / DISCLOSURE_FILE
            disclosure = (
                json.loads(disclosure_path.read_text())
                if disclosure_path.exists()
                else None
            )
            batches.append(
                {"batch_id": payload["batch_id"], "payload": payload,
                 "disclosure": disclosure}
            )

    for batch in batches:
        page_dir = out_dir / batch["batch_id"]
        page_dir.mkdir(parents=True, exist_ok=True)
        (page_dir / "index.html").write_text(
            render_batch_page(batch["payload"], batch["disclosure"])
        )
    (out_dir / "index.html").write_text(render_index(batches))
    return out_dir
