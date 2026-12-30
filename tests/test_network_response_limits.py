"""Hard response-size limits are applied while streaming HTTP bodies."""

from __future__ import annotations

import gzip

import httpx
import pytest

from xenon.engine.context import AgentContext
from xenon.nodes.network_security import fetch_with_redirect_check
from xenon.nodes.tool_families import web_tools
from xenon.nodes.tool_node import ToolNode


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler), trust_env=False)


@pytest.mark.parametrize(("limit", "truncated"), [(128, True), (4096, False)])
def test_fetch_with_redirect_check_stops_reading_after_body_limit(
    limit: int, truncated: bool, monkeypatch
) -> None:
    monkeypatch.setattr(
        "xenon.nodes.network_security.resolve_host_ips",
        lambda _host: ["93.184.216.34"],
    )
    body = b"x" * 4096
    seen: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if request.url.path == "/redirect":
            return httpx.Response(302, headers={"Location": "/large"}, request=request)
        return httpx.Response(
            200,
            headers={"Content-Length": str(len(body))},
            stream=httpx.ByteStream(body),
            request=request,
        )

    with _client(respond) as client:
        response = fetch_with_redirect_check(
            client,
            "http://example.test/redirect",
            check_url=lambda _url: (True, ""),
            max_body_bytes=limit,
        )

    assert response.content == body[:limit]
    assert response.extensions["xenon_truncated"] is truncated
    assert response.headers["content-length"] == str(limit)
    assert seen == ["/redirect", "/large"]


def test_web_fetch_enforces_its_streaming_body_limit(monkeypatch) -> None:
    body = b"x" * 4096

    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"Content-Type": "text/plain", "Content-Length": str(len(body))},
            stream=httpx.ByteStream(body),
            request=request,
        )

    monkeypatch.setattr(web_tools, "MAX_WEB_RESPONSE_BYTES", 128)
    monkeypatch.setattr(
        "xenon.nodes.tool_node._ssrf_check_url", lambda _url: (True, "")
    )
    monkeypatch.setattr(
        "xenon.nodes.network_security.resolve_host_ips",
        lambda _host: ["93.184.216.34"],
    )
    monkeypatch.setattr(
        "xenon.nodes.tool_node._create_http_client",
        lambda **_kwargs: _client(respond),
    )

    result = ToolNode(
        "bounded", action_type="web_fetch", url="https://example.test/large"
    ).execute(AgentContext())

    assert result["success"] is True
    assert result["content"] == "x" * 128
    assert result["truncated"] is True


def test_bounded_fetch_rejects_compressed_response_after_identity_request(
    monkeypatch,
) -> None:
    body = gzip.compress(b"x" * 10000)
    encodings: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        encodings.append(request.headers.get("Accept-Encoding", ""))
        return httpx.Response(
            200,
            headers={
                "Content-Encoding": "gzip",
                "Content-Length": str(len(body)),
            },
            stream=httpx.ByteStream(body),
            request=request,
        )

    monkeypatch.setattr(
        "xenon.nodes.network_security.resolve_host_ips",
        lambda _host: ["93.184.216.34"],
    )
    with _client(respond) as client:
        with pytest.raises(ValueError, match="identity encoding"):
            fetch_with_redirect_check(
                client,
                "https://example.test/compressed",
                check_url=lambda _url: (True, ""),
                max_body_bytes=128,
            )
    assert encodings == ["identity"]
