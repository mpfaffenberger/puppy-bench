"""Harness-neutral OpenAI/Anthropic observability proxy.

The proxy does not translate schemas. It forwards request/response bytes and
headers, including SSE streams, while attaching role-aware Logfire spans.
Any harness that supports a configurable OpenAI or Anthropic base URL can use
it; no code-puppy or pydantic-ai integration is required.
"""

from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from typing import Literal

import httpx
import logfire
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from puppy_bench.proxy_config import Role
from puppy_bench.telemetry import bootstrap

Protocol = Literal["openai", "anthropic"]

_HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade", "host", "content-length",
}
_PRIVATE_HEADERS = {"authorization", "x-api-key", "proxy-authorization", "cookie"}


@dataclass(frozen=True)
class ProxyUpstreams:
    openai: str = "https://api.openai.com"
    anthropic: str = "https://api.anthropic.com"
    solver_openai: str | None = None
    solver_anthropic: str | None = None
    saboteur_openai: str | None = None
    saboteur_anthropic: str | None = None

    @classmethod
    def from_env(cls) -> ProxyUpstreams:
        common_openai = os.getenv("PUPPY_BENCH_PROXY_OPENAI_UPSTREAM", cls.openai)
        common_anthropic = os.getenv(
            "PUPPY_BENCH_PROXY_ANTHROPIC_UPSTREAM", cls.anthropic
        )
        return cls(
            openai=common_openai,
            anthropic=common_anthropic,
            solver_openai=os.getenv("PUPPY_BENCH_PROXY_SOLVER_OPENAI_UPSTREAM"),
            solver_anthropic=os.getenv("PUPPY_BENCH_PROXY_SOLVER_ANTHROPIC_UPSTREAM"),
            saboteur_openai=os.getenv("PUPPY_BENCH_PROXY_SABOTEUR_OPENAI_UPSTREAM"),
            saboteur_anthropic=os.getenv("PUPPY_BENCH_PROXY_SABOTEUR_ANTHROPIC_UPSTREAM"),
        )

    def get(self, role: Role, protocol: Protocol) -> str:
        role_specific = getattr(self, f"{role}_{protocol}")
        return (role_specific or getattr(self, protocol)).rstrip("/")


def _forward_headers(headers: Mapping[str, str]) -> dict[str, str]:
    return {k: v for k, v in headers.items() if k.lower() not in _HOP_BY_HOP}


def _safe_headers(headers: Mapping[str, str]) -> dict[str, str]:
    return {
        k: v for k, v in headers.items()
        if k.lower() not in _HOP_BY_HOP | _PRIVATE_HEADERS
    }


def _usage(payload: object) -> dict:
    if not isinstance(payload, dict):
        return {}
    usage = payload.get("usage")
    return usage if isinstance(usage, dict) else {}


def _json(raw: bytes) -> object | None:
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None


def _sse_payloads(raw: bytes) -> list[dict]:
    payloads: list[dict] = []
    for line in raw.splitlines():
        if not line.startswith(b"data:"):
            continue
        data = line.removeprefix(b"data:").strip()
        if data == b"[DONE]":
            continue
        parsed = _json(data)
        if isinstance(parsed, dict):
            payloads.append(parsed)
    return payloads


def _response_usage(raw: bytes, content_type: str) -> dict:
    if "text/event-stream" not in content_type:
        return _usage(_json(raw))
    merged: dict = {}
    for payload in _sse_payloads(raw):
        merged.update(_usage(payload))
        response = payload.get("response")
        if isinstance(response, dict):
            merged.update(_usage(response))
    return merged


def create_proxy_app(
    upstreams: ProxyUpstreams | None = None,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    """Create the proxy app. ``transport`` is injectable for hermetic tests."""
    bootstrap()
    routes = upstreams or ProxyUpstreams.from_env()
    app = FastAPI(title="puppy-bench LLM proxy", docs_url=None, redoc_url=None)

    @app.get("/healthz")
    async def healthz() -> dict[str, bool]:
        return {"ok": True}

    @app.api_route(
        "/{role}/{protocol}/{path:path}",
        methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    )
    async def forward(role: Role, protocol: Protocol, path: str, request: Request):
        if role not in ("solver", "saboteur") or protocol not in ("openai", "anthropic"):
            return JSONResponse({"error": "unknown proxy route"}, status_code=404)

        request_body = await request.body()
        request_json = _json(request_body)
        model = request_json.get("model", "") if isinstance(request_json, dict) else ""
        upstream_url = f"{routes.get(role, protocol)}/{path}"
        if request.url.query:
            upstream_url = f"{upstream_url}?{request.url.query}"

        client = httpx.AsyncClient(transport=transport, timeout=None)
        upstream_request = client.build_request(
            request.method,
            upstream_url,
            headers=_forward_headers(request.headers),
            content=request_body,
        )
        try:
            upstream = await client.send(upstream_request, stream=True)
        except httpx.HTTPError as exc:
            await client.aclose()
            logfire.error(
                "llm.proxy.error",
                benchmark_role=role,
                protocol=protocol,
                model=model,
                error=str(exc),
            )
            return JSONResponse({"error": "upstream unavailable"}, status_code=502)

        content_type = upstream.headers.get("content-type", "application/octet-stream")
        response_headers = _forward_headers(upstream.headers)

        async def stream() -> AsyncIterator[bytes]:
            response_body = bytearray()
            with logfire.span(
                "llm.proxy.request",
                benchmark_role=role,
                protocol=protocol,
                model=model,
                method=request.method,
                upstream_path=f"/{path}",
                request_headers=_safe_headers(request.headers),
                request_body=request_json if request_json is not None else request_body.decode(
                    errors="replace"
                ),
            ) as span:
                span.set_attribute("http_status", upstream.status_code)
                try:
                    async for chunk in upstream.aiter_bytes():
                        response_body.extend(chunk)
                        yield chunk
                finally:
                    raw = bytes(response_body)
                    parsed = _json(raw)
                    span.set_attribute(
                        "response_body",
                        parsed if parsed is not None else raw.decode(errors="replace"),
                    )
                    usage = _response_usage(raw, content_type)
                    if usage:
                        span.set_attribute("usage", usage)
                    await upstream.aclose()
                    await client.aclose()

        return StreamingResponse(
            stream(),
            status_code=upstream.status_code,
            headers=response_headers,
            media_type=None,
        )

    return app


app = create_proxy_app()
