"""Public read-only HTTP API for the vetted benchmark catalog."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import FastAPI, HTTPException, Query
from fastapi.encoders import jsonable_encoder

from puppy_bench.catalog import catalog_stats, list_rows, random_good_pr

app = FastAPI(
    root_path="/api/bench",
    title="Puppy Bench Catalog",
    version="1.0.0",
    description="Continuously vetted repositories and pull requests for SWE evaluation.",
)


@app.get("/health")
def health() -> dict:
    return {"ok": True, "at": datetime.now(UTC).isoformat()}


@app.get("/v1/stats")
def stats() -> dict:
    return catalog_stats()


@app.get("/v1/repos")
def repositories(
    status: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> list[dict]:
    return jsonable_encoder(list_rows("repositories", status=status, limit=limit, offset=offset))


@app.get("/v1/prs")
def pull_requests(
    status: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> list[dict]:
    return jsonable_encoder(list_rows("pull_requests", status=status, limit=limit, offset=offset))


@app.get("/v1/prs/random")
def random_pr(seed: int | None = None) -> dict:
    row = random_good_pr(seed)
    if row is None:
        raise HTTPException(status_code=404, detail="no vetted pull requests available")
    return jsonable_encoder(row)
