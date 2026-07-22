#!/usr/bin/env python3
"""Run (or resume) a full puppy-bench batch: the actual benchmark loop.

    mine -> seeded sample -> per instance: snapshot + env + baseline +
    humanized prompt -> control-or-sabotage (seeded) -> certify once ->
    every solver plays the same tree -> score -> rate -> leaderboard +
    paired McNemar stats.

Everything expensive is resumable: state persists after every transition,
so a crashed batch continues where it stopped instead of re-spending
tokens. Transcripts for every saboteur attempt and every solve land in
.puppy-bench/transcripts/<instance>/.

Usage:
    uv run python scripts/run_batch.py \
        --repos pallets/click,pydantic/pydantic --instances 8 \
        --solvers codex-gpt-5.6-luna,claude-code-claude-sonnet-5 \
        --saboteurs codex-gpt-5.6-luna,codex-gpt-5.6-terra \
        [--control-rate 0.2] [--seed 7] [--batch-id b-2026-07-20]

Requires PUPPY_BENCH_GITHUB_TOKEN (falls back to `gh auth token`).
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from full_flow import github_token  # noqa: E402
from live_eval import build_solver_image, ensure_agent_env_image  # noqa: E402

from puppy_bench.models import (  # noqa: E402
    CandidatePR,
    MatchResult,
    RefereeVerdict,
    SabotageManifest,
    SolverConfig,
    TaskInstance,
)
from puppy_bench.orchestration import (  # noqa: E402
    BatchSpec,
    CertOutcome,
    Executors,
    finalize_batch,
    load_state,
    plan_batch,
    run_batch,
    save_state,
)
from puppy_bench.referee.gate import (  # noqa: E402
    STRICT,
    GateInputs,
    collect_test_files,
    run_gate,
    uncommitted_paths,
)
from puppy_bench.referee.oracle_gen import (  # noqa: E402
    generate_manifest_guided,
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
from puppy_bench.scoring.ratings import RatingBook  # noqa: E402
from puppy_bench.scoring.score import ScoringPolicy, score_match  # noqa: E402
from puppy_bench.solver.adapter import assemble_prompt, run_solver  # noqa: E402
from puppy_bench.solver.humanize import humanize_prompt  # noqa: E402
from puppy_bench.config import settings  # noqa: E402
from puppy_bench.sourcing.discovery import discover_repos, parse_star_range  # noqa: E402
from puppy_bench.sourcing.miner import Miner, passes_filters  # noqa: E402
from puppy_bench.sourcing.prospector import ProspectorDB  # noqa: E402
from puppy_bench.sourcing.snapshot import SnapshotBuilder  # noqa: E402
from puppy_bench.transcripts import save_transcript  # noqa: E402

SCORING_TOML = REPO_ROOT / "configs" / "scoring.toml"


def log(msg: str) -> None:
    print(msg, flush=True)


# -- containerized code-puppy runner (shared by both roles) -----------------

def _container_run(
    image: str, command: list[str], workspace: Path, timeout: int
) -> ContainerResult:
    import subprocess

    args = [
        "docker", "run", "--rm",
        "-v", f"{workspace.resolve()}:/workspace",
        "-v", f"{Path.home() / '.code_puppy'}:/root/.code_puppy",
        # code-puppy resolves --agent by NAME from ~/.code_puppy/agents.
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


# -- executor factory -------------------------------------------------------

class RealExecutors:
    """Docker/LLM-backed phase implementations for the orchestrator."""

    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.builder = SnapshotBuilder()
        self.policy = ScoringPolicy.load(SCORING_TOML)

    # ---- helpers ----------------------------------------------------------

    @staticmethod
    def _clean_copy(task: TaskInstance) -> Path:
        return Path(task.workspace_path).parent / f"{task.instance_id}.clean"

    # ---- build ------------------------------------------------------------

    def build_instance(self, candidate: CandidatePR) -> TaskInstance:
        task = self.builder.build(candidate)
        workspace = Path(task.workspace_path)
        task.sandbox_image = build_image(workspace)
        task.test_command = discover_test_command(workspace)
        quarantined, baseline = snapshot_flake_check(
            task.sandbox_image, workspace, task.test_command,
            runs=settings.baseline_check_runs,
        )
        task.quarantined_tests = sorted(quarantined)
        if not baseline_is_usable(baseline, quarantined):
            failing = sorted(baseline.failed_ids - quarantined)
            detail = "; ".join(
                r.message for r in baseline.records if not r.passed and r.message
            )[:600]
            raise RuntimeError(
                f"clean-tree suite fails: {failing[:5]}"
                + (f" | {detail}" if detail else "")
            )
        # clean copy + PR-derived oracles BEFORE any sabotage
        clean_copy = self._clean_copy(task)
        if clean_copy.exists():
            shutil.rmtree(clean_copy)
        shutil.copytree(workspace, clean_copy, symlinks=True)
        pr_changed = uncommitted_paths(clean_copy)
        harvested = pr_derived_oracles(task, pr_changed, clean_copy)
        log(f"  oracles: {len(harvested)} PR-derived file(s)")
        if not self.args.no_humanize:
            task.solver_prompt = humanize_prompt(task, assemble_prompt(task))
            log(f"  humanized prompt: {'yes' if task.solver_prompt else 'fallback'}")
        return task

    # ---- certify ----------------------------------------------------------

    def certify(self, task: TaskInstance, saboteur_model: str) -> CertOutcome:
        workspace = Path(task.workspace_path)
        clean_copy = self._clean_copy(task)
        pr_changed = uncommitted_paths(clean_copy)

        def saboteur_edits(ws: Path) -> set[str]:
            edits: set[str] = set()
            for p in uncommitted_paths(ws) | pr_changed:
                ours, clean = ws / p, clean_copy / p
                if ours.is_file() != clean.is_file() or (
                    ours.is_file() and ours.read_bytes() != clean.read_bytes()
                ):
                    edits.add(p)
            return edits

        def gate_fn(ws: Path, manifest: SabotageManifest):
            edited = saboteur_edits(ws)
            sab_suite = run_suite(task.sandbox_image, ws, task.test_command)
            generate_manifest_guided(task, manifest)
            oracle_clean, oracle_sab = validate_oracles(
                task.sandbox_image, clean_copy, ws, task.instance_id
            )
            return run_gate(GateInputs(
                manifest=manifest,
                sabotaged_suite=sab_suite,
                oracle_clean=oracle_clean,
                oracle_sabotaged=oracle_sab,
                edited_paths=edited,
                pr_changed_paths=pr_changed,
                clean_tests=collect_test_files(clean_copy, edited),
                sabotaged_tests=collect_test_files(ws, edited),
                quarantined=frozenset(task.quarantined_tests),
            ), policy=STRICT)

        agent_image = ensure_agent_env_image(task.sandbox_image)

        def runner(command: list[str], ws: Path) -> ContainerResult:
            return _container_run(
                agent_image, [*command, "-m", saboteur_model],
                ws, self.args.sabotage_timeout,
            )

        driver = SaboteurDriver(runner, agent_json=Path("saboteur"), generation=0)
        outcome = driver.run(task, gate_fn)
        for attempt in outcome.attempts:
            save_transcript(
                task.instance_id, "sabotage",
                f"{saboteur_model}--attempt-{attempt.attempt}",
                stdout=attempt.stdout, stderr=attempt.stderr,
            )
        verdict = outcome.attempts[-1].gate.verdict.value if (
            outcome.attempts and outcome.attempts[-1].gate
        ) else "; ".join(outcome.retry_reasons)[-200:]
        return CertOutcome(
            certified=outcome.certified, manifest=outcome.manifest, verdict=verdict
        )

    # ---- solve ------------------------------------------------------------

    def solve(
        self,
        task: TaskInstance,
        solver: SolverConfig,
        manifest: SabotageManifest | None,
        control: bool,
    ) -> MatchResult:
        source = Path(task.workspace_path)
        scratch = source.parent / f"{task.instance_id}.solve-{solver.id}"
        if scratch.exists():
            shutil.rmtree(scratch)
        shutil.copytree(source, scratch, symlinks=True)
        try:
            scratch_task = task.model_copy(update={"workspace_path": str(scratch)})

            agent_image = ensure_agent_env_image(task.sandbox_image)

            def runner(command: list[str], ws: Path, cfg: SolverConfig) -> ContainerResult:
                return _container_run(agent_image, command, ws, cfg.timeout_seconds)

            solve = run_solver(solver, scratch_task, runner)
            save_transcript(task.instance_id, "solve", solver.id,
                            stdout=solve.stdout, stderr=solve.stderr)

            upstream = run_suite(task.sandbox_image, scratch, task.test_command)
            quarantined = set(task.quarantined_tests)
            if control:
                return MatchResult(
                    match_id="x", batch_id="x",
                    instance_id=task.instance_id, solver_id=solver.id,
                    saboteur_generation=0,
                    referee_verdict=RefereeVerdict.CERTIFIED,
                    solver_won=upstream.all_passing(quarantined),
                    rated=False, control=True,
                    false_positive_reports=len(solve.reports),
                    wall_clock_seconds=solve.wall_clock_seconds,
                )
            oracle = run_oracles(task.sandbox_image, scratch, task.instance_id)
            scores, solver_won = score_match(
                reports=solve.reports,
                manifest=manifest,
                oracle_result=oracle,
                upstream_result=upstream,
                quarantined=quarantined,
                churn_lines=solve.diff_stats.insertions + solve.diff_stats.deletions,
                policy=self.policy,
            )
            return MatchResult(
                match_id="x", batch_id="x",
                instance_id=task.instance_id, solver_id=solver.id,
                saboteur_generation=0,
                referee_verdict=RefereeVerdict.CERTIFIED,
                scores=scores, solver_won=solver_won, rated=True,
                false_positive_reports=len(solve.reports),
                wall_clock_seconds=solve.wall_clock_seconds,
            )
        finally:
            if not self.args.keep_scratch:
                shutil.rmtree(scratch, ignore_errors=True)


# -- main -------------------------------------------------------------------

def solver_configs(models: list[str], timeout: int) -> list[SolverConfig]:
    return [
        SolverConfig(
            id=f"code-puppy-{m}",
            command=["code-puppy", "-p", "{prompt}", "-m", m],
            timeout_seconds=timeout,
        )
        for m in models
    ]


def mine_candidates(repos: list[str], token: str) -> list[CandidatePR]:
    miner = Miner(repos, tokens=[token])
    pool: list[CandidatePR] = []
    for repo in repos:
        try:
            good = miner.mine_repo(repo)
        except Exception as exc:  # noqa: BLE001 - keep mining the rest
            log(f"[mine] {repo}: ERROR {exc}")
            continue
        log(f"[mine] {repo}: {len(good)} candidates pass filters")
        pool.extend(good)
    return [c for c in pool if passes_filters(c)]


def catalog_candidates(url: str, *, limit: int = 200) -> list[CandidatePR]:
    """Fetch pre-vetted PRs from the hosted catalog; failures are a soft
    fallback because benchmark execution must not depend on one API."""
    import httpx

    try:
        response = httpx.get(
            f"{url.rstrip('/')}/v1/prs",
            params={"status": "good", "limit": min(limit, 200)},
            timeout=15.0,
        )
        response.raise_for_status()
        return [
            CandidatePR.model_validate(row["candidate_json"])
            for row in response.json()
            if row.get("candidate_json")
        ]
    except (httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
        log(f"[catalog] unavailable ({exc}); falling back")
        return []


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repos", default="",
                        help="comma-separated owner/name (skip to auto-discover)")
    parser.add_argument("--discover", type=int, default=12, metavar="N",
                        help="discover N repos via GitHub search when --repos "
                             "is not given (default: 12)")
    parser.add_argument("--stars", default="100..",
                        help="star band for discovery (default: 100+, no max)")
    parser.add_argument(
        "--catalog-url",
        default=os.getenv("PUPPY_BENCH_CATALOG_URL", "https://code-puppy.dev/api/bench"),
        help="hosted vetted-PR catalog",
    )
    parser.add_argument("--no-catalog", action="store_true",
                        help="skip the hosted vetted-PR catalog")
    parser.add_argument("--no-pool", action="store_true",
                        help="ignore the prospector's vetted pool")
    parser.add_argument("--instances", type=int, default=8)
    parser.add_argument("--seed", type=int, default=int(time.time()) % 100_000)
    parser.add_argument("--solvers", required=True, help="comma-separated model ids")
    parser.add_argument("--saboteurs", required=True, help="comma-separated model ids")
    parser.add_argument("--control-rate", type=float, default=0.2)
    parser.add_argument("--batch-id", default=time.strftime("b-%Y%m%d-%H%M%S"))
    parser.add_argument("--sabotage-timeout", type=int, default=1200)
    parser.add_argument("--solve-timeout", type=int, default=1800)
    parser.add_argument("--no-humanize", action="store_true")
    parser.add_argument("--keep-scratch", action="store_true")
    args = parser.parse_args()

    build_solver_image()
    solvers = solver_configs(args.solvers.split(","), args.solve_timeout)

    state = load_state(args.batch_id)
    if state is not None:
        log(f"[batch] resuming {args.batch_id}: "
            f"{len(state.results)} matches already done")
    else:
        stars = parse_star_range(args.stars)
        settings.min_stars, settings.max_stars = stars
        candidates = [] if args.no_catalog else catalog_candidates(args.catalog_url)
        if len(candidates) >= args.instances:
            log(f"[catalog] using {len(candidates)} hosted, pre-vetted PRs")
        else:
            token = github_token()
            if args.repos:
                repos = args.repos.split(",")
            else:
                vetted = [] if args.no_pool else ProspectorDB.load().vetted_repos()
                if vetted:
                    repos = vetted[: args.discover]
                    log(f"[pool] {len(repos)} locally vetted repos")
                else:
                    repos = discover_repos(
                        token, n=args.discover, seed=args.seed, stars=stars
                    )
                    log(f"[discover] cold discovery of {len(repos)} repos "
                        f"in {args.stars} band")
            mined = mine_candidates(repos, token)
            by_key = {(c.repo, c.pr_number): c for c in [*candidates, *mined]}
            candidates = list(by_key.values())
        if not candidates:
            sys.exit("no candidates passed filters; widen --repos")
        spec = BatchSpec(
            batch_id=args.batch_id, seed=args.seed, n_instances=args.instances,
            control_rate=args.control_rate,
            saboteur_models=args.saboteurs.split(","),
            solver_ids=[s.id for s in solvers],
        )
        state = plan_batch(spec, candidates)
        save_state(state)
        controls = sum(p.control for p in state.plans)
        log(f"[batch] {args.batch_id}: {len(state.plans)} instances "
            f"({controls} controls), seed={state.spec.seed}")

    book = RatingBook()
    executors = RealExecutors(args)
    run_batch(
        state,
        Executors(
            build_instance=executors.build_instance,
            certify=executors.certify,
            solve=executors.solve,
        ),
        solvers,
        book,
        log=log,
    )
    paths = finalize_batch(state, book)
    log(f"[batch] leaderboard: {paths['leaderboard']}")
    log(f"[batch] paired stats: {paths['paired']}")
    ready = sum(p.status == "ready" for p in state.plans)
    log(f"[batch] done: {ready}/{len(state.plans)} instances played, "
        f"{len(state.results)} matches recorded")
    return 0


if __name__ == "__main__":
    sys.exit(main())
