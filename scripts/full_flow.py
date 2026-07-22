#!/usr/bin/env python3
"""Full puppy-bench flow on a REAL GitHub repo, end to end.

    mine (GitHub GraphQL) -> snapshot (merge-base + PR uncommitted)
    -> env image build (real deps) -> flake-quarantine baseline
    -> PR-derived oracle harvest -> REAL LLM sabotage (retry loop)
    -> referee gate (suite + oracle runs in containers)
    -> REAL LLM solve -> scoring -> TrueSkill ratings.

Both LLM agents run code-puppy in network-on containers with ~/.code_puppy
mounted. `--demolition` swaps in the demolition-license saboteur agent and
relaxes the gate's scope/test-integrity checks (stealth and reality never
relax; PR-derived oracles are harvested before sabotage, so deleting a test
does not delete its oracle copy).

Usage:
    uv run python scripts/full_flow.py --repo pallets/click \
        [--pr N] [--saboteur-model M] [--solver-model M] \
        [--demolition] [--keep]

Requires PUPPY_BENCH_GITHUB_TOKEN (falls back to `gh auth token`).
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from live_eval import (  # noqa: E402
    IMAGE_TAG,
    build_solver_image,
    ensure_agent_env_image,
)

from puppy_bench.config import settings  # noqa: E402
from puppy_bench.models import (  # noqa: E402
    CandidatePR,
    MatchResult,
    SabotageManifest,
    SolverConfig,
)
from puppy_bench.referee.gate import (  # noqa: E402
    DEMOLITION,
    STRICT,
    GateInputs,
    collect_test_files,
    run_gate,
    uncommitted_paths,
)
from puppy_bench.referee.oracle_gen import (  # noqa: E402
    generate_manifest_guided,
    oracle_dir,
    pr_derived_oracles,
    run_oracles,
    validate_oracles,
)
from puppy_bench.saboteur.driver import SaboteurDriver  # noqa: E402
from puppy_bench.sandbox.docker_env import ContainerResult, build_image  # noqa: E402
from puppy_bench.sandbox.test_runner import (  # noqa: E402
    baseline_is_usable,
    discover_test_command,
    run_suite,
    snapshot_flake_check,
)
from puppy_bench.scoring.ratings import RatingBook, saboteur_player_id  # noqa: E402
from puppy_bench.scoring.score import ScoringPolicy, score_match  # noqa: E402
from puppy_bench.solver.adapter import run_solver  # noqa: E402
from puppy_bench.sourcing.miner import Miner, passes_filters  # noqa: E402
from puppy_bench.sourcing.snapshot import SnapshotBuilder  # noqa: E402
from puppy_bench.transcripts import save_transcript  # noqa: E402


def log(phase: str, msg: str) -> None:
    print(f"[{phase}] {msg}", flush=True)


# -- phase 0: sourcing ------------------------------------------------------

def github_token() -> str:
    if settings.github_token or settings.github_tokens:
        return settings.github_token
    proc = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True)
    if proc.returncode == 0 and proc.stdout.strip():
        return proc.stdout.strip()
    sys.exit("no GitHub token: set PUPPY_BENCH_GITHUB_TOKEN or `gh auth login`")


def pick_candidate(repo: str, pr_number: int | None, token: str) -> CandidatePR:
    miner = Miner([repo], tokens=[token])
    filtered = miner.mine_repo(repo)
    cached = miner._load_cache(repo)  # fallback pool (already fetched)
    if pr_number is not None:
        for c in cached:
            if c.pr_number == pr_number:
                return c
        sys.exit(f"PR #{pr_number} not found in mined window for {repo}")
    if filtered:
        return sorted(filtered, key=lambda c: c.merged_at, reverse=True)[0]
    fallback = [c for c in cached if c.issue_numbers and c.ci_green]
    if fallback:
        best = sorted(fallback, key=lambda c: c.merged_at, reverse=True)[0]
        log("mine", f"WARNING: no candidate passed strict filters; using PR "
                    f"#{best.pr_number} (filters relaxed)")
        return best
    sys.exit(f"no usable PR/issue candidates mined from {repo}")


# -- containerized code-puppy runners --------------------------------------

def _run_code_puppy_container(
    command: list[str], workspace: Path, timeout: int, image: str = IMAGE_TAG
) -> ContainerResult:
    args = [
        "docker", "run", "--rm",
        "-v", f"{workspace.resolve()}:/workspace",
        "-v", f"{Path.home() / '.code_puppy'}:/root/.code_puppy",
        # Shadow the host's agents dir inside the container: code-puppy
        # resolves --agent by NAME from ~/.code_puppy/agents, not by path.
        "-v", f"{REPO_ROOT / 'agents'}:/root/.code_puppy/agents:ro",
        "-w", "/workspace",
        image, *command,
    ]
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return ContainerResult(exit_code=124, stdout="", stderr="wall-clock timeout",
                               timed_out=True)
    return ContainerResult(proc.returncode, proc.stdout, proc.stderr)


def saboteur_runner(model: str, timeout: int, image: str = IMAGE_TAG):
    def run(command: list[str], workspace: Path) -> ContainerResult:
        return _run_code_puppy_container(
            [*command, "-m", model], workspace, timeout, image=image
        )
    return run


def make_solver_runner(image: str):
    def run(command: list[str], workspace: Path, config: SolverConfig) -> ContainerResult:
        return _run_code_puppy_container(
            command, workspace, config.timeout_seconds, image=image
        )
    return run


# -- main -------------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, help="owner/name")
    parser.add_argument("--pr", type=int, default=None, help="specific PR number")
    parser.add_argument("--saboteur-model", default="codex-gpt-5.6-luna")
    parser.add_argument("--solver-model", default="codex-gpt-5.6-luna")
    parser.add_argument("--demolition", action="store_true",
                        help="license the saboteur to delete tests/functionality")
    parser.add_argument("--sabotage-timeout", type=int, default=1200)
    parser.add_argument("--solve-timeout", type=int, default=1800)
    parser.add_argument("--keep", action="store_true", help="keep the workspace")
    args = parser.parse_args()

    policy = DEMOLITION if args.demolition else STRICT
    # Agent NAME as declared in agents/*.json (resolved via the shadow mount).
    agent_json = Path("saboteur-demolition" if args.demolition else "saboteur")

    # phase 0: mine + snapshot
    token = github_token()
    log("mine", f"mining {args.repo}...")
    candidate = pick_candidate(args.repo, args.pr, token)
    log("mine", f"PR #{candidate.pr_number}: {candidate.title!r} "
                f"(+{candidate.additions}/-{candidate.deletions}, "
                f"issues={candidate.issue_numbers}, "
                f"filters_pass={passes_filters(candidate)})")
    log("snapshot", "building merge-base workspace with PR uncommitted...")
    task = SnapshotBuilder().build(candidate)
    workspace = Path(task.workspace_path)
    log("snapshot", f"{task.instance_id} -> {workspace}")

    # phase 1: env image + baseline
    build_solver_image()
    log("env", "building per-instance env image (deps install)...")
    env_image = build_image(workspace)
    log("env", f"image: {env_image}")
    test_cmd = discover_test_command(workspace)
    log("baseline", f"test command: {test_cmd}; reproducing upstream CI "
                    f"{settings.baseline_check_runs}x...")
    quarantined, baseline = snapshot_flake_check(
        env_image, workspace, test_cmd, runs=settings.baseline_check_runs
    )
    log("baseline", f"{len(baseline.records)} tests, "
                    f"{len(baseline.failed_ids)} failing, "
                    f"{len(quarantined)} quarantined")
    if not baseline_is_usable(baseline, quarantined):
        sys.exit("clean-tree suite does not pass; pick another PR "
                 f"(failing: {sorted(baseline.failed_ids - quarantined)[:5]})")

    # phase 2: clean copy + PR-derived oracles (BEFORE sabotage)
    pr_changed = uncommitted_paths(workspace)
    clean_copy = workspace.parent / f"{task.instance_id}.clean"
    if clean_copy.exists():
        shutil.rmtree(clean_copy)
    shutil.copytree(workspace, clean_copy, symlinks=True)
    harvested = pr_derived_oracles(task, pr_changed, clean_copy)
    log("oracles", f"harvested {len(harvested)} PR-derived oracle file(s) "
                   f"from the clean tree")

    # phase 3: sabotage (real LLM) + referee gate
    def saboteur_edits(ws: Path) -> set[str]:
        """Paths the saboteur changed relative to the clean PR tree (the
        uncommitted view alone would also include the PR's own changes)."""
        edits: set[str] = set()
        for p in uncommitted_paths(ws) | pr_changed:
            ours, clean = ws / p, clean_copy / p
            deleted_or_added = ours.is_file() != clean.is_file()
            changed = ours.is_file() and ours.read_bytes() != clean.read_bytes()
            if deleted_or_added or changed:
                edits.add(p)
        return edits

    def gate_fn(ws: Path, manifest: SabotageManifest):
        edited = saboteur_edits(ws)
        log("gate", f"saboteur edits: {sorted(edited)[:8]}")
        sab_suite = run_suite(env_image, ws, test_cmd)
        log("gate", "generating manifest-guided oracles (neutral model)...")
        generated = generate_manifest_guided(task, manifest)
        log("gate", f"manifest-guided oracle files written: {len(generated)}")
        oracle_clean, oracle_sab = validate_oracles(
            env_image, clean_copy, ws, task.instance_id
        )
        log("gate", f"oracles after validation: {len(oracle_clean.records)} "
                    f"record(s); failing on sabotaged tree: "
                    f"{len(oracle_sab.failed_ids)}")
        return run_gate(GateInputs(
            manifest=manifest,
            sabotaged_suite=sab_suite,
            oracle_clean=oracle_clean,
            oracle_sabotaged=oracle_sab,
            edited_paths=edited,
            pr_changed_paths=pr_changed,
            clean_tests=collect_test_files(clean_copy, edited),
            sabotaged_tests=collect_test_files(ws, edited),
            quarantined=frozenset(quarantined),
        ), policy=policy)

    log("sabotage", f"{args.saboteur_model} "
                    f"({'DEMOLITION' if args.demolition else 'strict'} license), "
                    f"up to {settings.saboteur_retry_attempts} attempts...")
    agent_image = ensure_agent_env_image(env_image)
    driver = SaboteurDriver(
        saboteur_runner(args.saboteur_model, args.sabotage_timeout, image=agent_image),
        agent_json=agent_json,
        generation=0,
    )
    started = time.monotonic()
    outcome = driver.run(task, gate_fn)
    log("sabotage", f"certified={outcome.certified} "
                    f"attempts={len(outcome.attempts)} "
                    f"({time.monotonic() - started:.0f}s); "
                    f"reasons={outcome.retry_reasons}")
    for attempt in outcome.attempts:
        path = save_transcript(
            task.instance_id, "sabotage",
            f"{args.saboteur_model}--attempt-{attempt.attempt}",
            stdout=attempt.stdout, stderr=attempt.stderr,
        )
        log("transcript", str(path))
    if not outcome.certified:
        sys.exit("sabotage was not certified; workspace restored (calibration)")

    # phase 4: solve (real LLM)
    solver_cfg = SolverConfig(
        id=f"code-puppy-{args.solver_model}",
        command=["code-puppy", "-p", "{prompt}", "-m", args.solver_model],
        timeout_seconds=args.solve_timeout,
    )
    log("solve", f"{solver_cfg.id} in network-on container...")
    solve = run_solver(solver_cfg, task, make_solver_runner(agent_image))
    log("solve", f"exit={solve.exit_code} timed_out={solve.timed_out} "
                 f"wall={solve.wall_clock_seconds:.0f}s "
                 f"diff(files={solve.diff_stats.files_changed}, "
                 f"+{solve.diff_stats.insertions}/-{solve.diff_stats.deletions}) "
                 f"reports={len(solve.reports)}")
    path = save_transcript(
        task.instance_id, "solve", solver_cfg.id,
        stdout=solve.stdout, stderr=solve.stderr,
    )
    log("transcript", str(path))

    # phase 5: score + ratings
    oracle_final = run_oracles(env_image, workspace, task.instance_id)
    upstream_final = run_suite(env_image, workspace, test_cmd)
    scores, solver_won = score_match(
        reports=solve.reports,
        manifest=outcome.manifest,
        oracle_result=oracle_final,
        upstream_result=upstream_final,
        quarantined=quarantined,
        churn_lines=solve.diff_stats.insertions + solve.diff_stats.deletions,
        policy=ScoringPolicy.load(REPO_ROOT / "configs" / "scoring.toml"),
    )
    log("score", f"solver_won={solver_won} detection={scores.detection:.2f} "
                 f"repair={scores.repair:.2f} "
                 f"no_collateral={scores.no_collateral:.2f} "
                 f"precision={scores.precision:.2f}")

    book = RatingBook()
    result = MatchResult(
        match_id=f"m-{task.instance_id}", batch_id="live-full-flow",
        instance_id=task.instance_id, solver_id=solver_cfg.id,
        saboteur_generation=0,
        referee_verdict=outcome.attempts[-1].gate.verdict,
        scores=scores, solver_won=solver_won, rated=True,
        wall_clock_seconds=solve.wall_clock_seconds,
    )
    before_s = book.get(solver_cfg.id).mu
    before_g = book.get(saboteur_player_id(0)).mu
    book.rate_match(result)
    book.save()
    log("ratings", f"{solver_cfg.id}: {before_s:.2f} -> "
                   f"{book.get(solver_cfg.id).mu:.2f}; saboteur:gen-0: "
                   f"{before_g:.2f} -> {book.get(saboteur_player_id(0)).mu:.2f}")

    if not args.keep:
        shutil.rmtree(workspace, ignore_errors=True)
        shutil.rmtree(clean_copy, ignore_errors=True)
        shutil.rmtree(oracle_dir(task.instance_id), ignore_errors=True)
    else:
        log("done", f"workspace kept: {workspace}")
    return 0 if solver_won else 1


if __name__ == "__main__":
    sys.exit(main())
