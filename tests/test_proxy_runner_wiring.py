"""Production runner wiring to the role-aware LLM proxy."""

from puppy_bench.config import settings
from puppy_bench.models import SolverConfig
from puppy_bench.saboteur.driver import container_agent_runner
from puppy_bench.sandbox.docker_env import ContainerResult
from puppy_bench.solver.adapter import container_solver_runner


def test_solver_runner_injects_solver_proxy_env(monkeypatch, tmp_path):
    seen = {}

    def fake_run(*args, **kwargs):
        seen.update(kwargs)
        return ContainerResult(0, "", "")

    monkeypatch.setattr("puppy_bench.solver.adapter.run_in_container", fake_run)
    monkeypatch.setattr(settings, "llm_proxy_url", "http://proxy:8080")
    runner = container_solver_runner("env:test")
    runner(["agent"], tmp_path, SolverConfig(id="x", command=["agent"]))
    assert seen["network"] is True
    assert seen["env"]["OPENAI_BASE_URL"] == "http://proxy:8080/solver/openai/v1"


def test_saboteur_runner_injects_saboteur_proxy_env(monkeypatch, tmp_path):
    seen = {}

    def fake_run(*args, **kwargs):
        seen.update(kwargs)
        return ContainerResult(0, "", "")

    monkeypatch.setattr("puppy_bench.saboteur.driver.run_in_container", fake_run)
    monkeypatch.setattr(settings, "llm_proxy_url", "http://proxy:8080")
    runner = container_agent_runner("env:test")
    runner(["agent"], tmp_path)
    assert seen["env"]["ANTHROPIC_BASE_URL"] == (
        "http://proxy:8080/saboteur/anthropic"
    )
