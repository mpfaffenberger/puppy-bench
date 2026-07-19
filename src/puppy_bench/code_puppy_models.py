"""Generate minimal Code Puppy model registries for benchmark roles."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from puppy_bench.proxy_config import Role, proxy_env

ModelProtocol = Literal["openai", "anthropic"]


def proxy_model_id(role: Role) -> str:
    return f"puppy-bench-{role}"


def proxy_model_config(
    role: Role,
    *,
    protocol: ModelProtocol,
    model_name: str,
    proxy_url: str,
    api_key_env: str = "PUPPY_BENCH_PROXY_API_KEY",
    context_length: int = 200_000,
) -> dict:
    """One ``extra_models.json`` entry targeting the role-specific proxy."""
    endpoints = proxy_env(role, proxy_url)
    url = (
        endpoints["OPENAI_BASE_URL"]
        if protocol == "openai"
        else endpoints["ANTHROPIC_BASE_URL"]
    )
    return {
        "type": f"custom_{protocol}",
        "name": model_name,
        "custom_endpoint": {
            "url": url,
            "api_key": f"${api_key_env}",
        },
        "context_length": context_length,
    }


def write_role_config(
    directory: Path,
    role: Role,
    *,
    protocol: ModelProtocol,
    model_name: str,
    proxy_url: str,
    api_key_env: str = "PUPPY_BENCH_PROXY_API_KEY",
    context_length: int = 200_000,
) -> str:
    """Write a minimal mountable Code Puppy home and return its model id."""
    model_id = proxy_model_id(role)
    directory.mkdir(parents=True, exist_ok=True)
    model = proxy_model_config(
        role,
        protocol=protocol,
        model_name=model_name,
        proxy_url=proxy_url,
        api_key_env=api_key_env,
        context_length=context_length,
    )
    (directory / "extra_models.json").write_text(
        json.dumps({model_id: model}, indent=2) + "\n"
    )
    (directory / "puppy.cfg").write_text(f"model = {model_id}\nyolo_mode = true\n")
    return model_id
