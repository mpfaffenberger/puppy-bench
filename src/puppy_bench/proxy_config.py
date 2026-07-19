"""Dependency-free environment contract for the LLM proxy."""

from typing import Literal

Role = Literal["solver", "saboteur"]


def proxy_env(role: Role, proxy_url: str) -> dict[str, str]:
    """Standard provider variables understood by endpoint-configurable harnesses."""
    root = proxy_url.rstrip("/")
    return {
        "OPENAI_BASE_URL": f"{root}/{role}/openai/v1",
        "OPENAI_API_BASE": f"{root}/{role}/openai/v1",
        "ANTHROPIC_BASE_URL": f"{root}/{role}/anthropic",
        "ANTHROPIC_API_URL": f"{root}/{role}/anthropic",
    }
