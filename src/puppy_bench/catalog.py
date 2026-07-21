"""PostgreSQL-backed catalog of continuously vetted repositories and PRs."""

from __future__ import annotations

import json
import os
import random
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row

from puppy_bench.models import CandidatePR

MIGRATIONS_DIR = Path(__file__).resolve().parent / "sql"


def database_url() -> str:
    url = os.getenv("PUPPY_BENCH_DATABASE_URL", "")
    if not url:
        raise RuntimeError("PUPPY_BENCH_DATABASE_URL is not set")
    return url


@contextmanager
def connect(url: str | None = None):
    with psycopg.connect(url or database_url(), row_factory=dict_row) as conn:
        yield conn


def migrate(url: str | None = None) -> None:
    """Apply idempotent SQL migrations in filename order."""
    with connect(url) as conn:
        for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
            conn.execute(path.read_text())
        conn.commit()


def upsert_repository(
    repo: str,
    *,
    stars: int,
    candidates_seen: int,
    status: str = "mined",
    failure_reason: str = "",
    baseline_tests: int = 0,
) -> None:
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO repositories
                (full_name, stars, candidates_seen, status, failure_reason,
                 baseline_tests, last_checked_at)
            VALUES (%s, %s, %s, %s, %s, %s, now())
            ON CONFLICT (full_name) DO UPDATE SET
                stars = EXCLUDED.stars,
                candidates_seen = GREATEST(repositories.candidates_seen, EXCLUDED.candidates_seen),
                status = CASE
                    WHEN repositories.status = 'good' THEN 'good'
                    ELSE EXCLUDED.status
                END,
                failure_reason = CASE
                    WHEN repositories.status = 'good' THEN repositories.failure_reason
                    ELSE EXCLUDED.failure_reason
                END,
                baseline_tests = GREATEST(repositories.baseline_tests, EXCLUDED.baseline_tests),
                last_checked_at = now(),
                updated_at = now()
            """,
            (repo, stars, candidates_seen, status, failure_reason, baseline_tests),
        )


def upsert_candidate(
    candidate: CandidatePR,
    *,
    status: str = "mined",
    failure_reason: str = "",
    baseline_tests: int = 0,
) -> None:
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO pull_requests
                (repo_full_name, pr_number, title, issue_numbers, issue_texts,
                 base_ref, base_sha, head_sha, merged_at, changed_files,
                 additions, deletions, ci_green, stars, status,
                 failure_reason, baseline_tests, candidate_json, last_checked_at)
            VALUES
                (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now())
            ON CONFLICT (repo_full_name, pr_number) DO UPDATE SET
                title = EXCLUDED.title,
                issue_numbers = EXCLUDED.issue_numbers,
                issue_texts = EXCLUDED.issue_texts,
                base_ref = EXCLUDED.base_ref,
                base_sha = EXCLUDED.base_sha,
                head_sha = EXCLUDED.head_sha,
                merged_at = EXCLUDED.merged_at,
                changed_files = EXCLUDED.changed_files,
                additions = EXCLUDED.additions,
                deletions = EXCLUDED.deletions,
                ci_green = EXCLUDED.ci_green,
                stars = EXCLUDED.stars,
                status = EXCLUDED.status,
                failure_reason = EXCLUDED.failure_reason,
                baseline_tests = EXCLUDED.baseline_tests,
                candidate_json = EXCLUDED.candidate_json,
                last_checked_at = now(),
                updated_at = now()
            """,
            (
                candidate.repo,
                candidate.pr_number,
                candidate.title,
                candidate.issue_numbers,
                candidate.issue_texts,
                candidate.base_ref,
                candidate.base_sha,
                candidate.head_sha,
                candidate.merged_at,
                candidate.changed_files,
                candidate.additions,
                candidate.deletions,
                candidate.ci_green,
                candidate.stars,
                status,
                failure_reason,
                baseline_tests,
                json.dumps(candidate.model_dump(mode="json")),
            ),
        )


def catalog_stats() -> dict[str, int]:
    with connect() as conn:
        row = conn.execute(
            """
            SELECT
              (SELECT count(*) FROM repositories) AS repositories,
              (SELECT count(*) FROM repositories WHERE status='good') AS good_repositories,
              (SELECT count(*) FROM pull_requests) AS pull_requests,
              (SELECT count(*) FROM pull_requests WHERE status='good') AS good_pull_requests
            """
        ).fetchone()
    return dict(row)


def list_rows(table: str, *, status: str | None, limit: int, offset: int) -> list[dict]:
    if table not in {"repositories", "pull_requests"}:
        raise ValueError("invalid catalog table")
    where = "WHERE status = %s" if status else ""
    params: tuple[Any, ...] = (status, limit, offset) if status else (limit, offset)
    with connect() as conn:
        rows = conn.execute(
            f"SELECT * FROM {table} {where} ORDER BY updated_at DESC LIMIT %s OFFSET %s",
            params,
        ).fetchall()
    return [dict(row) for row in rows]


def pending_candidates(limit: int = 10) -> list[CandidatePR]:
    """Oldest unverified candidates for the worker's deep-vet queue."""
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT candidate_json FROM (
                SELECT DISTINCT ON (p.repo_full_name)
                    p.candidate_json, p.first_seen_at
                FROM pull_requests p
                JOIN repositories r ON r.full_name = p.repo_full_name
                WHERE p.status IN ('mined', 'verifying')
                  AND r.status NOT IN ('rejected', 'error')
                ORDER BY p.repo_full_name,
                    CASE p.status WHEN 'verifying' THEN 0 ELSE 1 END,
                    p.first_seen_at
            ) diverse
            ORDER BY first_seen_at
            LIMIT %s
            """,
            (limit,),
        ).fetchall()
    return [CandidatePR.model_validate(row["candidate_json"]) for row in rows]


def random_good_pr(seed: int | None = None) -> dict | None:
    """Seedable random selection without loading the whole table."""
    with connect() as conn:
        count = conn.execute(
            "SELECT count(*) AS n FROM pull_requests WHERE status='good'"
        ).fetchone()["n"]
        if not count:
            return None
        offset = random.Random(seed).randrange(count)
        row = conn.execute(
            """SELECT * FROM pull_requests WHERE status='good'
               ORDER BY repo_full_name, pr_number OFFSET %s LIMIT 1""",
            (offset,),
        ).fetchone()
    return dict(row)
