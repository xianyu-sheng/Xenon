"""Hard response-size limits are applied while streaming real HTTP bodies."""

from __future__ import annotations

import gzip
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import httpx
import pytest

from xenon.engine.context import AgentContext
from xenon.nodes.network_security import fetch_with_redirect_check
from xenon.nodes.tool_families import web_tools
from xenon.nodes.tool_node import ToolNode


@pytest.mark.parametrize(("limit", "truncated"), [(128, True), (4096, False)])
def test_fetch_with_redirect_check_stops_reading_after_body_limit(
    limit: int, truncated: bool
) -> None:
    body = b"x" * 4096
    seen: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            seen.append(self.path)
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", "/large")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    url = f"http://127.0.0.1:{server.server_port}/redirect"
    try:
        with httpx.Client(follow_redirects=False, timeout=5) as client:
            response = fetch_with_redirect_check(
                client,
                url,
                check_url=lambda _url: (True, ""),
                max_body_bytes=limit,
            )

        assert response.content == body[:limit]
        assert response.extensions["xenon_truncated"] is truncated
        assert response.headers["content-length"] == str(limit)
        assert seen == ["/redirect", "/large"]
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)


def test_web_fetch_enforces_its_streaming_body_limit(monkeypatch) -> None:
    body = b"x" * 4096

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    url = f"http://127.0.0.1:{server.server_port}/large"
    monkeypatch.setattr(web_tools, "MAX_WEB_RESPONSE_BYTES", 128)
    monkeypatch.setattr("xenon.nodes.tool_node._ssrf_check_url", lambda _url: (True, ""))
    try:
        result = ToolNode("bounded", action_type="web_fetch", url=url).execute(
            AgentContext()
        )

        assert result["success"] is True
        assert result["content"] == "x" * 128
        assert result["truncated"] is True
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)


def test_bounded_fetch_rejects_compressed_response_after_identity_request() -> None:
    body = gzip.compress(b"x" * 10000)
    encodings: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            encodings.append(self.headers.get("Accept-Encoding", ""))
            self.send_response(200)
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    url = f"http://127.0.0.1:{server.server_port}/compressed"
    try:
        with httpx.Client(follow_redirects=False, timeout=5) as client:
            with pytest.raises(ValueError, match="identity encoding"):
                fetch_with_redirect_check(
                    client,
                    url,
                    check_url=lambda _url: (True, ""),
                    max_body_bytes=128,
                )
        assert encodings == ["identity"]
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)
