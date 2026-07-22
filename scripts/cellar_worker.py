#!/usr/bin/env python3
"""Run tool-using Qwen test attempts for recommended but rejected PRs."""

from __future__ import annotations

import argparse
import os
import time

from puppy_bench.catalog import (
    agent_test_candidates,
    candidate_failure_reason,
    migrate,
    save_agent_test,
)
from puppy_bench.sourcing.sommelier import DEFAULT_MODEL
from puppy_bench.sourcing.test_agent import run_test_agent


def log(message: str) -> None:
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {message}", flush=True)


def attempt_one() -> bool:
    candidates = agent_test_candidates(1)
    if not candidates:
        return False
    candidate = candidates[0]
    label = f"{candidate.repo}#{candidate.pr_number}"
    model = os.getenv("PUPPY_BENCH_CLASSIFIER_MODEL", DEFAULT_MODEL)
    save_agent_test(candidate, status="running", model=model)
    log(f"opening cellar for {label}")
    try:
        report, transcript = run_test_agent(
            candidate,
            endpoint=os.environ["PUPPY_BENCH_CLASSIFIER_URL"],
            api_key=os.environ["CHAOS_EMERALD_API_KEY"],
            model=model,
            prior_failure=candidate_failure_reason(candidate),
        )
        status = "passed" if report.outcome == "passed" else "failed"
        save_agent_test(
            candidate, status=status, report=report.model_dump(mode="json"),
            transcript=transcript, model=model,
        )
        log(f"{status.upper()} {label}: {report.diagnosis[:160]}")
    except Exception as exc:  # noqa: BLE001 - persist failed attempt
        save_agent_test(
            candidate, status="error",
            report={"error": f"{type(exc).__name__}: {exc}"[:1000]},
            model=model,
        )
        log(f"ERROR {label}: {type(exc).__name__}: {exc}")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--idle-seconds", type=int, default=60)
    args = parser.parse_args()
    migrate()
    while True:
        processed = attempt_one()
        if args.once:
            return 0
        if not processed:
            time.sleep(args.idle_seconds)


if __name__ == "__main__":
    raise SystemExit(main())
