#!/usr/bin/env python3
"""Continuous Qwen semantic classifier for mined PR candidates."""

from __future__ import annotations

import argparse
import os
import time

from puppy_bench.catalog import classification_candidates, migrate, save_classification
from puppy_bench.sourcing.sommelier import (
    DEFAULT_MODEL,
    PROMPT_VERSION,
    classify,
    fetch_pr_evidence,
    input_hash,
)


def log(message: str) -> None:
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {message}", flush=True)


def classify_batch(limit: int) -> int:
    endpoint = os.environ["PUPPY_BENCH_CLASSIFIER_URL"]
    api_key = os.environ["CHAOS_EMERALD_API_KEY"]
    github_token = os.environ["PUPPY_BENCH_GITHUB_TOKEN"]
    model = os.getenv("PUPPY_BENCH_CLASSIFIER_MODEL", DEFAULT_MODEL)
    candidates = classification_candidates(limit)
    for candidate in candidates:
        label = f"{candidate.repo}#{candidate.pr_number}"
        log(f"tasting {label}")
        save_classification(candidate, status="classifying", model=model)
        try:
            evidence = fetch_pr_evidence(candidate, github_token)
            digest = input_hash(evidence)
            result = classify(
                evidence, endpoint=endpoint, api_key=api_key, model=model
            )
            status = "recommended" if result.recommended else "not_recommended"
            save_classification(
                candidate,
                status=status,
                score=result.utility_score,
                classification=result.model_dump(mode="json"),
                model=model,
                prompt_version=PROMPT_VERSION,
                evidence_hash=digest,
            )
            log(
                f"{status.upper()} {label}: {result.utility_score:.3f} - "
                f"{result.primary_reason[:140]}"
            )
        except Exception as exc:  # noqa: BLE001 - queue item gets evidence
            save_classification(
                candidate,
                status="error",
                classification={"error": f"{type(exc).__name__}: {exc}"[:1000]},
                model=model,
                prompt_version=PROMPT_VERSION,
            )
            log(f"ERROR {label}: {type(exc).__name__}: {exc}")
    return len(candidates)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--batch-size", type=int, default=4)
    parser.add_argument("--interval", type=int, default=15)
    args = parser.parse_args()

    migrate()
    while True:
        processed = classify_batch(args.batch_size)
        if args.once:
            return 0
        if processed == 0:
            time.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())
