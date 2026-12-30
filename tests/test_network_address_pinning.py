"""Network policy pins each HTTP request to the address it validated."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import httpx
import pytest

from xenon.nodes import network_security


def test_allowlisted_host_is_still_checked_against_resolved_addresses(monkeypatch):
    monkeypatch.setattr(
        network_security, "resolve_host_ips", lambda _host: ["10.0.0.9"]
    )

    ok, reason = network_security.ssrf_check_url("https://api.github.com/repos/a/b")

    assert not ok
    assert "10.0.0.9" in reason


def test_fetch_pins_checked_address_and_preserves_host_and_tls_name(monkeypatch):
    monkeypatch.setattr(
        network_security, "resolve_host_ips", lambda _host: ["93.184.216.34"]
    )
    seen: list[tuple[str, str, str]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(
            (
                request.url.host,
                request.headers["host"],
                request.extensions.get("sni_hostname", ""),
            )
        )
        return httpx.Response(200, text="ok", request=request)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        response = network_security.fetch_with_redirect_check(
            client,
            "https://example.com:8443/data",
            headers={"Host": "untrusted.example", "Accept": "text/plain"},
        )

    assert seen == [("93.184.216.34", "example.com:8443", "example.com")]
    assert response.url == "https://example.com:8443/data"


def test_redirect_hops_are_resolved_and_pinned_independently(monkeypatch):
    addresses = {
        "first.example": ["93.184.216.34"],
        "second.example": ["1.1.1.1"],
    }
    resolved: list[str] = []

    def resolve(host: str) -> list[str]:
        resolved.append(host)
        return addresses[host]

    monkeypatch.setattr(network_security, "resolve_host_ips", resolve)
    seen: list[tuple[str, str, bool]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(
            (
                request.url.host,
                request.headers["host"],
                "authorization" in request.headers,
            )
        )
        if request.url.host == "93.184.216.34":
            return httpx.Response(
                302,
                headers={"Location": "https://second.example/final"},
                request=request,
            )
        return httpx.Response(200, text="done", request=request)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        response = network_security.fetch_with_redirect_check(
            client,
            "https://first.example/start",
            headers={"Authorization": "Bearer secret"},
        )

    assert resolved == ["first.example", "second.example"]
    assert seen == [
        ("93.184.216.34", "first.example", True),
        ("1.1.1.1", "second.example", False),
    ]
    assert response.url == "https://second.example/final"


def test_dns_change_to_private_address_is_blocked_before_connect(monkeypatch):
    answers = iter([["93.184.216.34"], ["127.0.0.1"]])
    monkeypatch.setattr(
        network_security, "resolve_host_ips", lambda _host: next(answers)
    )
    contacted: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        contacted.append(request)
        return httpx.Response(200, request=request)

    assert network_security.ssrf_check_url("https://example.com/")[0]
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(network_security.SSRFRedirectError, match="127.0.0.1"):
            network_security.fetch_with_redirect_check(client, "https://example.com/")

    assert not contacted


def test_redirect_to_private_address_is_blocked_before_second_connect(monkeypatch):
    addresses = {
        "first.example": ["93.184.216.34"],
        "private.example": ["10.0.0.8"],
    }
    monkeypatch.setattr(
        network_security,
        "resolve_host_ips",
        lambda host: addresses[host],
    )
    contacted: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        contacted.append(request.url.host)
        return httpx.Response(
            302,
            headers={"Location": "https://private.example/secret"},
            request=request,
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(network_security.SSRFRedirectError, match="10.0.0.8"):
            network_security.fetch_with_redirect_check(
                client, "https://first.example/start"
            )

    assert contacted == ["93.184.216.34"]


def test_explicit_http_proxy_receives_pinned_origin_and_original_host(monkeypatch):
    monkeypatch.setattr(
        network_security, "resolve_host_ips", lambda _host: ["93.184.216.34"]
    )
    observed: list[tuple[str, str]] = []

    class ProxyHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            observed.append((self.path, self.headers.get("Host", "")))
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *_args) -> None:
            return

    proxy = ThreadingHTTPServer(("127.0.0.1", 0), ProxyHandler)
    worker = Thread(target=proxy.serve_forever, daemon=True)
    worker.start()
    try:
        with httpx.Client(
            proxy=f"http://127.0.0.1:{proxy.server_port}",
            trust_env=False,
            timeout=5,
        ) as client:
            response = network_security.fetch_with_redirect_check(
                client, "http://example.com/data"
            )
        assert response.text == "ok"
        assert observed == [("http://93.184.216.34/data", "example.com")]
    finally:
        proxy.shutdown()
        proxy.server_close()
        worker.join(timeout=2)
