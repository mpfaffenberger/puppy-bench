"""Code Puppy-compatible model registry for the LLM proxy."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

ModelProtocol = Literal["openai", "anthropic"]
_SUPPORTED_TYPES = {
    "custom_openai": "openai",
    "custom_openai_responses": "openai",
    "custom_anthropic": "anthropic",
}


def _resolve(value: str) -> str:
    if value.startswith("$"):
        return os.getenv(value[1:], "")
    return value


@dataclass(frozen=True)
class ProxyModel:
    id: str
    protocol: ModelProtocol
    upstream_name: str
    endpoint: str
    api_key: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    context_length: int | None = None

    def upstream_headers(self) -> dict[str, str]:
        headers = {key: _resolve(value) for key, value in self.headers.items()}
        if not self.api_key:
            return headers
        key = _resolve(self.api_key)
        if self.protocol == "anthropic":
            headers.setdefault("x-api-key", key)
        else:
            headers.setdefault("authorization", f"Bearer {key}")
        return headers


@dataclass(frozen=True)
class ProxyModelRegistry:
    models: dict[str, ProxyModel] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path | None) -> ProxyModelRegistry:
        if path is None or not path.is_file():
            return cls()
        raw = json.loads(path.read_text())
        if not isinstance(raw, dict):
            raise ValueError("proxy model registry must be a JSON object")
        models: dict[str, ProxyModel] = {}
        for model_id, config in raw.items():
            model = _parse_model(model_id, config)
            if model is not None:
                models[model_id] = model
        return cls(models)

    @classmethod
    def from_env(cls) -> ProxyModelRegistry:
        raw = os.getenv("PUPPY_BENCH_PROXY_MODELS_FILE", "")
        return cls.load(Path(raw).expanduser() if raw else None)

    def get(self, model_id: str, protocol: ModelProtocol) -> ProxyModel | None:
        model = self.models.get(model_id)
        return model if model is not None and model.protocol == protocol else None

    def list_models(self, protocol: ModelProtocol | None = None) -> list[dict]:
        selected = [
            model for model in self.models.values()
            if protocol is None or model.protocol == protocol
        ]
        return [
            {
                "id": model.id,
                "object": "model",
                "owned_by": "puppy-bench-proxy",
                "protocol": model.protocol,
                "context_length": model.context_length,
            }
            for model in sorted(selected, key=lambda item: item.id)
        ]


def _parse_model(model_id: str, config: object) -> ProxyModel | None:
    if not isinstance(config, dict):
        return None
    protocol = _SUPPORTED_TYPES.get(config.get("type"))
    endpoint = config.get("custom_endpoint")
    if protocol is None or not isinstance(endpoint, dict) or not endpoint.get("url"):
        return None
    headers = endpoint.get("headers", {})
    return ProxyModel(
        id=model_id,
        protocol=protocol,
        upstream_name=str(config.get("name") or model_id),
        endpoint=str(endpoint["url"]).rstrip("/"),
        api_key=str(endpoint.get("api_key") or config.get("api_key") or ""),
        headers=headers if isinstance(headers, dict) else {},
        context_length=(
            config.get("context_length")
            if isinstance(config.get("context_length"), int)
            else None
        ),
    )
