#!/usr/bin/env python3
"""Continuous PostgreSQL-backed catalog worker.

Discovers active Python repos (100+ stars, no ceiling), mines recent
issue-linked PRs, and deep-vets queued candidates by cloning/snapshotting,
building the detected container environment, and running the real test
suite. No LLM is involved in the acceptance verdict: good means a
repeatable green baseline, not "the model felt optimistic".
"""

from __future__ import annotations

import argparse
import os
import random
import shutil
import subprocess
import time
from pathlib import Path

from puppy_bench.catalog import (
    migrate,
    pending_candidates,
    upsert_candidate,
    upsert_repository,
)
from puppy_bench.config import settings
from puppy_bench.sandbox.docker_env import build_image
from puppy_bench.sandbox.test_runner import (
    baseline_is_usable,
    discover_test_command,
    snapshot_flake_check,
)
from puppy_bench.sourcing.discovery import discover_repos
from puppy_bench.sourcing.miner import Miner
from puppy_bench.sourcing.snapshot import SnapshotBuilder


def log(message: str) -> None:
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {message}", flush=True)


def verify(candidate) -> tuple[bool, str, int]:
    task = SnapshotBuilder().build(candidate)
    workspace = Path(task.workspace_path)
    image = ""
    try:
        image = build_image(workspace)
        command = discover_test_command(workspace)
        quarantined, baseline = snapshot_flake_check(
            image, workspace, command, runs=settings.baseline_check_runs
        )
        ok = baseline_is_usable(baseline, quarantined)
        if ok:
            reason = ""
        elif baseline.exit_code == 0 and len(baseline.records) < settings.min_baseline_tests:
            reason = (
                f"insufficient real tests: {len(baseline.records)} "
                f"< {settings.min_baseline_tests}"
            )
        else:
            reason = "; ".join(
                r.message or r.test_id for r in baseline.records if not r.passed
            )[:1000]
        return ok, reason, len(baseline.records)
    except Exception as exc:  # noqa: BLE001 - queue item becomes a verdict
        return False, f"{type(exc).__name__}: {exc}"[:1000], 0
    finally:
        shutil.rmtree(workspace, ignore_errors=True)
        if image:
            subprocess.run(
                ["docker", "image", "rm", "-f", image],
                capture_output=True,
                check=False,
            )
        # Environment build layers can be tens of GB for ML repos. Keep
        # tagged base images, discard unreferenced build cache immediately.
        subprocess.run(
            ["docker", "builder", "prune", "-af"],
            capture_output=True,
            check=False,
        )


def vet_pending(limit: int) -> None:
    for candidate in pending_candidates(limit):
        log(f"vetting {candidate.repo}#{candidate.pr_number}")
        upsert_candidate(candidate, status="verifying")
        ok, reason, tests = verify(candidate)
        status = "good" if ok else "rejected"
        upsert_candidate(
            candidate, status=status, failure_reason=reason, baseline_tests=tests
        )
        upsert_repository(
            candidate.repo,
            stars=candidate.stars,
            candidates_seen=1,
            status=status,
            failure_reason=reason,
            baseline_tests=tests,
        )
        log(f"{status.upper()} {candidate.repo}#{candidate.pr_number}: {tests} tests")


def cycle(token: str, *, discover_count: int, verify_budget: int) -> None:
    # Drain known work first: after deploy/restart the public catalog should
    # gain vetted PRs immediately, not wait behind minutes of GitHub mining.
    vet_pending(verify_budget)

    repos = discover_repos(
        token,
        n=discover_count,
        seed=random.randrange(1 << 31),
        stars=(settings.min_stars, None),
        pushed_within_days=settings.window_max_days,
        pages=5,
    )
    miner = Miner([], tokens=[token])
    for repo in repos:
        try:
            candidates = miner.mine_repo(repo)
            stars = candidates[0].stars if candidates else 0
            upsert_repository(
                repo, stars=stars, candidates_seen=len(candidates), status="mined"
            )
            for candidate in candidates:
                upsert_candidate(candidate)
            log(f"mined {repo}: {len(candidates)} candidates")
        except Exception as exc:  # noqa: BLE001 - keep the cycle alive
            upsert_repository(
                repo, stars=0, candidates_seen=0, status="error",
                failure_reason=f"{type(exc).__name__}: {exc}"[:1000],
            )
            log(f"mine ERROR {repo}: {exc}")



def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--interval", type=int, default=900)
    parser.add_argument("--discover", type=int, default=30)
    parser.add_argument("--verify-budget", type=int, default=6)
    args = parser.parse_args()

    token = os.getenv("PUPPY_BENCH_GITHUB_TOKEN", "")
    if not token:
        raise SystemExit("PUPPY_BENCH_GITHUB_TOKEN is required")
    migrate()
    while True:
        started = time.monotonic()
        try:
            cycle(token, discover_count=args.discover, verify_budget=args.verify_budget)
        except Exception as exc:  # noqa: BLE001 - daemon must survive cycles
            log(f"cycle ERROR: {type(exc).__name__}: {exc}")
        log(f"cycle complete in {time.monotonic() - started:.0f}s")
        if args.once:
            return 0
        time.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())
