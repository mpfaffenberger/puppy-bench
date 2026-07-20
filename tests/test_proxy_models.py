"""Code Puppy-format proxy model registry."""

import json

from puppy_bench.proxy_models import ProxyModelRegistry


def test_loads_proxyable_code_puppy_models_and_skips_oauth(tmp_path, monkeypatch):
    monkeypatch.setenv("PROVIDER_KEY", "very-secret")
    path = tmp_path / "proxy_models.json"
    path.write_text(json.dumps({
        "cheap-openai": {
            "type": "custom_openai",
            "name": "upstream/model",
            "custom_endpoint": {
                "url": "https://openai.example/v1",
                "api_key": "$PROVIDER_KEY",
                "headers": {"x-routing": "bench"},
            },
            "context_length": 123456,
        },
        "cheap-anthropic": {
            "type": "custom_anthropic",
            "name": "claude-cheap",
            "custom_endpoint": {
                "url": "https://anthropic.example",
                "api_key": "$PROVIDER_KEY",
            },
        },
        "oauth-not-magically-proxyable": {
            "type": "chatgpt_oauth",
            "name": "codex",
        },
    }))
    registry = ProxyModelRegistry.load(path)
    assert set(registry.models) == {"cheap-openai", "cheap-anthropic"}
    openai = registry.get("cheap-openai", "openai")
    assert openai.upstream_name == "upstream/model"
    assert openai.upstream_headers() == {
        "x-routing": "bench",
        "authorization": "Bearer very-secret",
    }
    assert registry.get("cheap-openai", "anthropic") is None
    assert [m["id"] for m in registry.list_models("anthropic")] == [
        "cheap-anthropic"
    ]


def test_missing_registry_is_empty(tmp_path):
    registry = ProxyModelRegistry.load(tmp_path / "nope.json")
    assert registry.models == {}
    assert registry.list_models() == []
