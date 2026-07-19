"""Span export to parquet/JSONL + Logfire query wiring (issue #15)."""

import json

import httpx
import pytest

from puppy_bench.analysis.export import (
    ExportError,
    batch_spans_sql,
    export_batch,
    logfire_fetcher,
    write_rows,
)

ROWS = [
    {"trace_id": "t1", "span_id": "s1", "span_name": "batch", "attributes": {"batch_id": "b1"}},
    {"trace_id": "t1", "span_id": "s2", "span_name": "match", "attributes": {"match_id": "m1"}},
]


def _pyarrow_available() -> bool:
    try:
        import pyarrow  # noqa: F401
    except ImportError:
        return False
    return True


def test_batch_spans_sql_targets_the_batch():
    sql = batch_spans_sql("b42")
    assert "'b42'" in sql and "span_name = 'batch'" in sql


def test_write_rows_parquet_or_jsonl_fallback(tmp_path):
    out = write_rows(ROWS, tmp_path / "b1.parquet")
    if _pyarrow_available():
        assert out.suffix == ".parquet" and out.stat().st_size > 0
    else:
        assert out.suffix == ".jsonl"  # no batch silently dropped
        lines = [json.loads(x) for x in out.read_text().splitlines()]
        assert [r["span_id"] for r in lines] == ["s1", "s2"]


def test_export_batch_uses_injected_fetcher(tmp_path):
    seen: dict = {}

    def fetch(sql: str) -> list[dict]:
        seen["sql"] = sql
        return ROWS

    out = export_batch("b1", fetch=fetch, out_dir=tmp_path)
    assert out.exists() and "b1" in seen["sql"]


def test_logfire_fetcher_requires_token(monkeypatch):
    monkeypatch.delenv("LOGFIRE_READ_TOKEN", raising=False)
    with pytest.raises(ExportError, match="LOGFIRE_READ_TOKEN"):
        logfire_fetcher()


def test_logfire_fetcher_queries_with_bearer_auth():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer sekret"
        assert "sql" in dict(request.url.params)
        return httpx.Response(200, json={"rows": ROWS})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    fetch = logfire_fetcher("sekret", client=client)
    assert fetch(batch_spans_sql("b1")) == ROWS
