"""Logfire bootstrap + benchmark-semantic span hierarchy.

Ref: docs/09-observability.md, issues #10 and #11.

Span hierarchy:

    [batch]   batch_id, seed, window, solver_ids, saboteur_generation
      [match] match_id, instance_id, repo_hash, solver_id, saboteur_generation
        [phase:sabotage]     attempts, manifest_bug_classes, retry_reasons
        [phase:referee_gate] verdict, rejection_reason, oracle_test_count
        [phase:solve]        telemetry_fidelity, wall_clock, exit_status, diff_stats
        [phase:score]        component scores, outcome, rating_delta, budget_credit

pydantic-ai auto-spans (via code-puppy's baked-in logfire-api call sites) nest
underneath automatically once ``logfire.instrument_pydantic_ai()`` runs.

Export targets: Logfire cloud (LOGFIRE_TOKEN) or any OTLP endpoint
(OTEL_EXPORTER_OTLP_ENDPOINT) for self-hosted retention.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Any

import logfire

from puppy_bench.config import settings

_configured = False


def bootstrap(environment: str | None = None) -> None:
    """Configure Logfire once. Safe to call repeatedly."""
    global _configured
    if _configured:
        return
    send = bool(os.environ.get("LOGFIRE_TOKEN") or os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"))
    logfire.configure(
        service_name="puppy-bench",
        environment=environment or settings.environment,
        send_to_logfire=send or False,
    )
    # pydantic-ai is present inside Code Puppy harness environments, but it
    # is deliberately not a core puppy-bench dependency (API/catalog workers
    # don't need a whole agent SDK). Instrument it when available only.
    try:
        logfire.instrument_pydantic_ai()
    except ImportError:
        pass
    _configured = True


@contextmanager
def batch_span(
    batch_id: str,
    *,
    seed: int,
    window: str,
    solver_ids: list[str],
    saboteur_generation: int,
):
    bootstrap()
    with logfire.span(
        "batch",
        batch_id=batch_id,
        seed=seed,
        window=window,
        solver_ids=solver_ids,
        saboteur_generation=saboteur_generation,
    ) as span:
        yield span


@contextmanager
def match_span(
    match_id: str,
    *,
    instance_id: str,
    repo_hash: str,
    solver_id: str,
    saboteur_generation: int,
):
    bootstrap()
    with logfire.span(
        "match",
        match_id=match_id,
        instance_id=instance_id,
        repo_hash=repo_hash,
        solver_id=solver_id,
        saboteur_generation=saboteur_generation,
    ) as span:
        yield span


@contextmanager
def phase_span(phase: str, **attributes: Any):
    """One of: sabotage, referee_gate, solve, score. Domain attributes may be
    passed up front or set on the yielded span as results materialize."""
    bootstrap()
    with logfire.span(f"phase:{phase}", phase=phase, **attributes) as span:
        yield span
