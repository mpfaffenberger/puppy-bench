"""Harness settings, loaded from env / .env.

Keep policy here (weights live in configs/scoring.toml; solver definitions in
configs/solvers/*.toml) - this module is only runtime wiring.
"""

from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PUPPY_BENCH_", env_file=".env", extra="ignore")

    environment: str = "dev"
    data_dir: Path = Path(".puppy-bench")
    configs_dir: Path = Path("configs")
    agents_dir: Path = Path("agents")
    lineage_repo_dir: Path = Path(".puppy-bench/saboteur-lineage")

    github_token: str = ""
    github_tokens: list[str] = []  # optional rotation pool

    # Harness-neutral LLM proxy. Inside a container network this is normally
    # http://puppy-bench-proxy:8080 (the proxy's service/container alias).
    llm_proxy_url: str = ""

    # Mining window (days ago); see docs/02-task-sourcing.md
    window_min_days: int = 0
    window_max_days: int = 60
    min_changed_lines: int = 20
    max_changed_lines: int = 800
    min_changed_files: int = 1
    max_changed_files: int = 15
    # Star band: floor keeps engineering hygiene, ceiling (None = no cap)
    # steers discovery toward repos too obscure to be memorized.
    min_stars: int = 100
    max_stars: int | None = None

    # Sandbox limits (docs/03-sandbox.md)
    container_cpus: float = 2.0
    container_memory: str = "4g"
    sabotage_timeout_seconds: int = 1800
    gate_timeout_seconds: int = 1800
    solve_timeout_seconds: int = 3600
    score_timeout_seconds: int = 1800

    # Saboteur
    saboteur_retry_attempts: int = 3
    max_bugs_per_instance: int = 3

    # Evolution (docs/08-self-modification.md)
    base_credit_chars: int = 200
    self_mod_review_threshold_chars: int = 2000  # human approval above this
    self_mod_always_review: bool = False

    # Admission reproduces already-merged/green upstream CI once. Repeated
    # runs remain reserved for adversarial oracle/sabotage validation.
    baseline_check_runs: int = 1
    flake_check_runs: int = 3
    min_baseline_tests: int = 10


settings = Settings()
