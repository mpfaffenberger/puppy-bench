"""Harness-neutral OpenAI/Anthropic proxy tests."""

import json

import httpx
from fastapi.testclient import TestClient

from puppy_bench.llm_proxy import ProxyUpstreams, create_proxy_app
from puppy_bench.proxy_config import proxy_env


def test_proxy_env_has_role_specific_standard_provider_urls():
    solver = proxy_env("solver", "http://proxy:8080/")
    saboteur = proxy_env("saboteur", "http://proxy:8080")
    assert solver["OPENAI_BASE_URL"] == "http://proxy:8080/solver/openai/v1"
    assert solver["ANTHROPIC_BASE_URL"] == "http://proxy:8080/solver/anthropic"
    assert saboteur["OPENAI_BASE_URL"].startswith("http://proxy:8080/saboteur/")


def test_openai_request_is_transparent_and_role_routed():
    seen = {}

    def upstream(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["authorization"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "id": "chat-1",
                "choices": [{"message": {"content": "woof"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 2},
            },
        )

    app = create_proxy_app(
        ProxyUpstreams(openai="https://openai.example", anthropic="https://a.example"),
        transport=httpx.MockTransport(upstream),
    )
    response = TestClient(app).post(
        "/solver/openai/v1/chat/completions?beta=yes",
        headers={"authorization": "Bearer secret"},
        json={"model": "cheap-model", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert response.status_code == 200
    assert response.json()["choices"][0]["message"]["content"] == "woof"
    assert seen == {
        "url": "https://openai.example/v1/chat/completions?beta=yes",
        "authorization": "Bearer secret",
        "body": {"model": "cheap-model", "messages": [{"role": "user", "content": "hi"}]},
    }


def test_anthropic_sse_bytes_are_not_rewritten():
    raw = (
        b'event: message_start\ndata: {"type":"message_start",'
        b'"message":{"usage":{"input_tokens":7}}}\n\n'
        b'event: message_delta\ndata: {"type":"message_delta",'
        b'"usage":{"output_tokens":3}}\n\n'
    )

    def upstream(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://anthropic.example/v1/messages"
        assert request.headers["x-api-key"] == "secret"
        return httpx.Response(
            200,
            content=raw,
            headers={"content-type": "text/event-stream"},
        )

    app = create_proxy_app(
        ProxyUpstreams(openai="https://o.example", anthropic="https://anthropic.example"),
        transport=httpx.MockTransport(upstream),
    )
    response = TestClient(app).post(
        "/saboteur/anthropic/v1/messages",
        headers={"x-api-key": "secret"},
        json={"model": "claude-test", "stream": True, "messages": []},
    )
    assert response.status_code == 200
    assert response.content == raw
    assert response.headers["content-type"].startswith("text/event-stream")


def test_health_check_never_touches_upstream():
    def explode(_: httpx.Request) -> httpx.Response:
        raise AssertionError("health check called upstream")

    app = create_proxy_app(transport=httpx.MockTransport(explode))
    assert TestClient(app).get("/healthz").json() == {"ok": True}
