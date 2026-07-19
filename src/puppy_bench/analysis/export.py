"""Post-batch parquet export of span data.

Ref: docs/09-observability.md and issue #15.

Logfire cloud-tier retention may be shorter than the analysis horizon, so
after each batch we pull the batch's spans through the Logfire query API and
persist them locally as parquet (pyarrow, optional dependency - install the
``analysis`` extra). Falls back to JSONL when pyarrow is unavailable so no
batch data is ever silently dropped.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path

import httpx

from puppy_bench.config import settings

LOGFIRE_QUERY_URL = "https://logfire-api.pydantic.dev/v1/query"

#: pulls every span (and its attributes) under a batch's trace
_BATCH_SPANS_SQL = """\
SELECT trace_id, span_id, parent_span_id, span_name, start_timestamp,
       end_timestamp, duration, attributes
FROM records
WHERE trace_id IN (
    SELECT trace_id FROM records
    WHERE span_name = 'batch' AND attributes ->> 'batch_id' = '{batch_id}'
)
"""

#: (sql) -> rows. Injectable for tests.
SpanFetcher = Callable[[str], list[dict]]


class ExportError(RuntimeError):
    pass


def logfire_fetcher(
    read_token: str | None = None, *, client: httpx.Client | None = None
) -> SpanFetcher:
    """Fetch rows via the Logfire query API (JSON row format)."""
    token = read_token or os.environ.get("LOGFIRE_READ_TOKEN", "")
    if not token:
        raise ExportError("LOGFIRE_READ_TOKEN not configured")

    def fetch(sql: str) -> list[dict]:
        http = client or httpx.Client()
        resp = http.get(
            LOGFIRE_QUERY_URL,
            params={"sql": sql},
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=60.0,
        )
        resp.raise_for_status()
        return resp.json().get("rows", [])

    return fetch


def batch_spans_sql(batch_id: str) -> str:
    return _BATCH_SPANS_SQL.format(batch_id=batch_id)


def write_rows(rows: list[dict], out_path: Path) -> Path:
    """Write rows as parquet; JSONL fallback when pyarrow is missing."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError:
        fallback = out_path.with_suffix(".jsonl")
        with fallback.open("w") as f:
            for row in rows:
                f.write(json.dumps(row, default=str) + "\n")
        return fallback
    # attributes stay JSON-encoded strings: schema-stable across batches
    normalized = [
        {**row, "attributes": json.dumps(row.get("attributes"), default=str)}
        for row in rows
    ]
    table = pa.Table.from_pylist(normalized)
    pq.write_table(table, out_path)
    return out_path


def export_batch(
    batch_id: str,
    *,
    fetch: SpanFetcher | None = None,
    out_dir: Path | None = None,
) -> Path:
    """Export one batch's spans. Returns the written file path."""
    fetch = fetch or logfire_fetcher()
    rows = fetch(batch_spans_sql(batch_id))
    out_dir = out_dir or settings.data_dir / "span-exports"
    return write_rows(rows, out_dir / f"{batch_id}.parquet")
