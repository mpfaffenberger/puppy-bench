#!/usr/bin/env python3
"""The prospector: a 24/7 loop that maintains the vetted repo pool.

Each cycle: GitHub-search a fresh repo draw (star band, recent push) ->
mine PR/issue candidates -> deep-vet a budgeted number of repos (env
image build + clean-tree baseline, no LLM tokens) -> ingest finished
batch outcomes. `run_batch` then samples from proven repos instead of
gambling on cold discovery.

Usage:
    uv run python scripts/prospector.py --once           # one cycle
    uv run python scripts/prospector.py --loop           # run forever
    uv run python scripts/prospector.py --status         # show the pool

Requires PUPPY_BENCH_GITHUB_TOKEN (falls back to `gh auth token`).
"""

from __future__ import annotations

import argparse
import random
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from full_flow import github_token  # noqa: E402

from puppy_bench.sourcing.discovery import discover_repos, parse_star_range  # noqa: E402
from puppy_bench.sourcing.miner import Miner  # noqa: E402
from puppy_bench.sourcing.prospector import ProspectorDB, run_cycle  # noqa: E402


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def show_status(db: ProspectorDB) -> int:
    vetted = db.vetted_repos()
    print(f"pool: {len(db.repos)} repos tracked, {len(vetted)} vetted")
    for repo in vetted[:20]:
        r = db.repos[repo]
        print(f"  {repo}: {r.baseline_tests} tests, "
              f"{r.candidates_seen} candidates, "
              f"{r.instances_certified} certified in batches")
    rejected = [r for r in db.repos.values() if r.baseline_ok is False]
    if rejected:
        print(f"rejected ({len(rejected)}):")
        for r in sorted(rejected, key=lambda x: x.repo)[:10]:
            print(f"  {r.repo}: {r.fail_reason[:90]}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once", action="store_true")
    mode.add_argument("--loop", action="store_true")
    mode.add_argument("--status", action="store_true")
    parser.add_argument("--interval", type=int, default=1800,
                        help="seconds between cycles in --loop (default 30m)")
    parser.add_argument("--discover", type=int, default=25, metavar="N")
    parser.add_argument("--stars", default="200..2000")
    parser.add_argument("--verify-budget", type=int, default=5,
                        help="max deep-vets (env builds) per cycle")
    args = parser.parse_args()

    db = ProspectorDB.load()
    if args.status:
        return show_status(db)

    token = github_token()
    stars = parse_star_range(args.stars)
    miner = Miner([], tokens=[token])

    def discover() -> list[str]:
        # fresh seed each cycle: the prospector EXPLORES; batches are the
        # thing that needs seeded reproducibility, not the pantry.
        return discover_repos(
            token, n=args.discover, seed=random.randrange(1 << 30), stars=stars
        )

    def mine(repo: str):
        return miner.mine_repo(repo)

    while True:
        started = time.monotonic()
        log("cycle start")
        try:
            run_cycle(
                db,
                discover=discover,
                mine=mine,
                verify_budget=args.verify_budget,
                log=log,
            )
        except Exception as exc:  # noqa: BLE001 - the loop must survive
            log(f"cycle ERROR (continuing): {type(exc).__name__}: {exc}")
        vetted = db.vetted_repos()
        log(f"cycle done in {time.monotonic() - started:.0f}s; "
            f"pool: {len(db.repos)} tracked / {len(vetted)} vetted")
        if args.once:
            return 0
        time.sleep(args.interval)


if __name__ == "__main__":
    sys.exit(main())
