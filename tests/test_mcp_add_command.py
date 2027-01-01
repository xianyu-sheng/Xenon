"""Regression pair for ``/mcp add`` connection reporting (#103).

The scripted server is a real loopback HTTP+SSE endpoint: GET opens the
stream and announces the POST endpoint, POST answers JSON-RPC.  No network
access and no mocks for the transport itself.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from xenon.mcp.registry import MCPRegistry
from xenon.repl.command_groups.resources import _cmd_mcp

pytestmark = pytest.mark.usefixtures("loopback_only")


class _Server(ThreadingHTTPServer):
    daemon_threads = True


class _ScriptedMCP:
    """Minimal local MCP server with switchable POST status and tool list."""

    def __init__(self, *, post_status: int = 200, tools: list[dict] | None = None):
        self.post_status = post_status
        self.tools = list(tools or [])
        self.messages: list[dict[str, Any]] = []
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._server = _Server(("127.0.0.1", 0), self._handler())
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            kwargs={"poll_interval": 0.02},
            daemon=True,
        )

    def __enter__(self) -> "_ScriptedMCP":
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        self._server.shutdown()
        self._server.server_close()

    @property
    def url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}/sse"

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: Any) -> None:
                pass

            def do_GET(self) -> None:  # noqa: N802 - http.server API
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self._write("event: endpoint\ndata: /messages?session=s1\n\n")
                # Keep the stream open until the test tears the server down.
                while not server._stop.wait(0.05):
                    try:
                        self._write(": keep-alive\n\n")
                    except OSError:
                        return

            def do_POST(self) -> None:  # noqa: N802 - http.server API
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b"{}"
                message = json.loads(raw)
                with server._lock:
                    server.messages.append(message)
                if server.post_status != 200:
                    self._reply(server.post_status, b"")
                    return
                if "id" not in message:
                    self._reply(202, b"")
                    return
                method = message.get("method")
                if method == "initialize":
                    result: dict[str, Any] = {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {},
                        "serverInfo": {"name": "scripted", "version": "1.0"},
                    }
                elif method == "tools/list":
                    result = {"tools": server.tools}
                else:
                    result = {}
                payload = {
                    "jsonrpc": "2.0",
                    "id": message["id"],
                    "result": result,
                }
                self._reply(200, json.dumps(payload).encode())

            def _reply(self, status: int, body: bytes) -> None:
                self.send_response(status)
                if body:
                    self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def _write(self, text: str) -> None:
                self.wfile.write(text.encode())
                self.wfile.flush()

        return Handler


class _FakeContext:
    def __init__(self) -> None:
        self.values: dict[str, Any] = {}

    def set(self, key: str, value: Any) -> None:
        self.values[key] = value


class _FakeREPL:
    def __init__(self) -> None:
        self._mcp_registry: MCPRegistry | None = None
        self.agent_context = _FakeContext()


@pytest.fixture
def persisted_servers(monkeypatch) -> list[tuple[str, dict[str, Any]]]:
    saved: list[tuple[str, dict[str, Any]]] = []

    def fake_save(name: str, **kwargs: Any) -> None:
        saved.append((name, kwargs))

    monkeypatch.setattr(
        "xenon.repl.provider_registry.save_mcp_server", fake_save
    )
    return saved


def _run_add(url: str, name: str = "scripted") -> tuple[str, MCPRegistry]:
    repl = _FakeREPL()
    result = _cmd_mcp(
        args=f"add {name} {url}",
        session_state={"_repl": repl},
    )
    assert repl._mcp_registry is not None
    return result, repl._mcp_registry


@pytest.mark.parametrize("status", [405, 503])
def test_mcp_add_reports_initialization_failure(status: int, persisted_servers):
    with _ScriptedMCP(post_status=status) as server:
        result, registry = _run_add(server.url)
        try:
            assert "连接失败" in result
            assert str(status) in result
            assert "已连接" not in result
            assert len(persisted_servers) == 1
            assert "session=s1" not in result
            repl = _FakeREPL()
            repl._mcp_registry = registry
            listed = _cmd_mcp(args="list", session_state={"_repl": repl})
            assert "连接/发现失败" in listed
            assert str(status) in listed
            assert "session=s1" not in listed
        finally:
            registry.close_all()


@pytest.mark.parametrize("message", ["", "   "])
def test_mcp_add_reports_blank_timeout(monkeypatch, persisted_servers, message):
    def timeout(self):
        raise TimeoutError(message)

    monkeypatch.setattr("xenon.mcp.client.MCPClient.list_tools", timeout)
    result, registry = _run_add("http://127.0.0.1:9/sse")
    try:
        assert "连接失败" in result
        assert "已连接" not in result
        assert registry.discovery_error("scripted") == "TimeoutError"
    finally:
        registry.close_all()


def test_mcp_add_keeps_success_for_empty_tool_list(persisted_servers):
    with _ScriptedMCP(tools=[]) as server:
        result, registry = _run_add(server.url)
        try:
            assert "已连接" in result
            assert "发现 0 个工具" in result
            assert registry.discovery_error("scripted") == ""
            methods = [message.get("method") for message in server.messages]
            assert methods == [
                "initialize",
                "notifications/initialized",
                "tools/list",
            ]
        finally:
            registry.close_all()


def test_failed_server_does_not_hide_healthy_server():
    with _ScriptedMCP(post_status=503) as failing, _ScriptedMCP(
        tools=[{"name": "read", "description": "r"}]
    ) as healthy:
        registry = MCPRegistry()
        try:
            registry.add_server("broken", url=failing.url)
            registry.add_server("good", url=healthy.url)
            discovered = registry.discover_tools()

            assert discovered["good"] == [{"name": "read", "description": "r"}]
            assert "good:read" in registry.tool_map
            assert "broken" not in discovered
            assert "503" in registry.discovery_error("broken")
            assert registry.discovery_error("good") == ""
        finally:
            registry.close_all()


def test_discovery_error_clears_after_recovery():
    with _ScriptedMCP(post_status=503) as server:
        registry = MCPRegistry()
        try:
            registry.add_server("flaky", url=server.url)
            registry.discover_tools()
            assert "503" in registry.discovery_error("flaky")

            server.post_status = 200
            discovered = registry.discover_tools()
            assert discovered["flaky"] == []
            assert registry.discovery_error("flaky") == ""
            repl = _FakeREPL()
            repl._mcp_registry = registry
            listed = _cmd_mcp(args="list", session_state={"_repl": repl})
            assert "连接/发现失败" not in listed
        finally:
            registry.close_all()


def test_mcp_refresh_reports_failed_server(persisted_servers):
    with _ScriptedMCP(post_status=503) as server:
        repl = _FakeREPL()
        repl._mcp_registry = MCPRegistry()
        repl._mcp_registry.add_server("broken", url=server.url)
        try:
            result = _cmd_mcp(
                args="refresh",
                session_state={"_repl": repl},
            )
            assert "失败" in result
            assert "broken" in result
            assert "503" in result
        finally:
            repl._mcp_registry.close_all()


def test_lazy_connect_failure_is_reported_and_retried(monkeypatch):
    registry = MCPRegistry()
    registry.add_server_pending("lazy", url="http://127.0.0.1:9/sse")

    def explode(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("lazy connect refused")

    monkeypatch.setattr(registry, "add_server", explode)
    registry.discover_tools()

    assert "lazy connect refused" in registry.discovery_error("lazy")
    assert "lazy" in registry.get_pending_server_names()

    repl = _FakeREPL()
    repl._mcp_registry = registry
    listed = _cmd_mcp(args="list", session_state={"_repl": repl})
    assert "连接失败（lazy connect refused）" in listed


def test_lazy_failure_without_message_stays_visible(monkeypatch):
    registry = MCPRegistry()
    registry.add_server_pending("lazy", url="http://127.0.0.1:9/sse")

    def timeout(*args, **kwargs):
        raise TimeoutError()

    monkeypatch.setattr(registry, "add_server", timeout)
    registry.discover_tools()
    assert registry.discovery_error("lazy") == "TimeoutError"
    assert "lazy" in registry.get_pending_server_names()


def test_mcp_remove_pending_clears_discovery_error(monkeypatch):
    registry = MCPRegistry()
    registry.add_server_pending("lazy", url="http://127.0.0.1:9/sse")
    registry.last_discovery_errors["lazy"] = "boom"
    monkeypatch.setattr(
        "xenon.repl.provider_registry.remove_mcp_server", lambda name: True
    )
    repl = _FakeREPL()
    repl._mcp_registry = registry

    result = _cmd_mcp(args="remove lazy", session_state={"_repl": repl})

    assert "已移除（惰性）" in result
    assert "lazy" not in registry.get_pending_server_names()
    assert registry.discovery_error("lazy") == ""


def test_unknown_tool_error_includes_server_failure_detail():
    with _ScriptedMCP(post_status=503) as server:
        registry = MCPRegistry()
        try:
            registry.add_server("broken", url=server.url)
            registry.discover_tools()
            with pytest.raises(ValueError, match="服务器连接/发现失败") as excinfo:
                registry.call_tool("broken:missing")
            assert "503" in str(excinfo.value)
        finally:
            registry.close_all()


def test_mcp_list_shows_healthy_pending_server():
    registry = MCPRegistry()
    registry.add_server_pending("idle", url="http://127.0.0.1:9/sse")
    repl = _FakeREPL()
    repl._mcp_registry = registry
    listed = _cmd_mcp(args="list", session_state={"_repl": repl})
    assert "idle" in listed
    assert "惰性（首次调用时连接）" in listed


def test_close_all_clears_discovery_errors():
    registry = MCPRegistry()
    registry.last_discovery_errors["broken"] = "boom"
    registry.close_all()
    assert registry.discovery_errors() == {}


def test_mcp_tools_reports_discovery_failure():
    with _ScriptedMCP(post_status=503) as server:
        repl = _FakeREPL()
        repl._mcp_registry = MCPRegistry()
        repl._mcp_registry.add_server("broken", url=server.url)
        try:
            result = _cmd_mcp(args="tools", session_state={"_repl": repl})
            assert "无可用 MCP 工具" in result
            assert "broken" in result
            assert "503" in result
        finally:
            repl._mcp_registry.close_all()
