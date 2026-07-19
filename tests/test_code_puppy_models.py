"""Minimal role-local Code Puppy registry generation."""

import json

from puppy_bench.code_puppy_models import proxy_model_config, write_role_config


def test_openai_solver_model_points_at_solver_route():
    model = proxy_model_config(
        "solver",
        protocol="openai",
        model_name="gpt-cheap",
        proxy_url="http://proxy:8080",
    )
    assert model["type"] == "custom_openai"
    assert model["name"] == "gpt-cheap"
    assert model["custom_endpoint"]["url"] == "http://proxy:8080/solver/openai/v1"


def test_write_anthropic_saboteur_home(tmp_path):
    model_id = write_role_config(
        tmp_path,
        "saboteur",
        protocol="anthropic",
        model_name="claude-cheap",
        proxy_url="http://proxy:8080",
        context_length=123_000,
    )
    registry = json.loads((tmp_path / "extra_models.json").read_text())
    assert model_id == "puppy-bench-saboteur"
    assert registry[model_id]["type"] == "custom_anthropic"
    assert registry[model_id]["custom_endpoint"]["url"].endswith(
        "/saboteur/anthropic"
    )
    assert (tmp_path / "puppy.cfg").read_text() == (
        "model = puppy-bench-saboteur\nyolo_mode = true\n"
    )


def test_role_specific_upstream_overrides_common_default():
    from puppy_bench.llm_proxy import ProxyUpstreams

    routes = ProxyUpstreams(
        openai="https://common.example",
        solver_openai="https://solver.example",
        saboteur_openai="https://sabotage.example",
    )
    assert routes.get("solver", "openai") == "https://solver.example"
    assert routes.get("saboteur", "openai") == "https://sabotage.example"
    assert routes.get("solver", "anthropic") == "https://api.anthropic.com"
