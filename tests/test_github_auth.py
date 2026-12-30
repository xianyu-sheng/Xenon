"""Tests for Xenon's shared GitHub credential resolution."""

from __future__ import annotations

import base64
from types import SimpleNamespace

import httpx
import pytest

import xenon.nodes.tool_node as tool_module
import xenon.repl.command_groups.skill as skill_commands
import xenon.utils.github_auth as github_auth
from xenon.engine.context import AgentContext
from xenon.nodes.tool_node import ToolNode
from xenon.utils.github_auth import github_auth_headers, load_github_token


@pytest.fixture(autouse=True)
def clear_github_auth_environment(monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("XENON_CREDENTIALS_PATH", raising=False)
    # These cases test env/credentials precedence only; the gh CLI fallback is
    # covered in test_github_auth_fallback.py.  Disable it so a developer
    # machine with `gh auth login` cannot leak a token into the assertions.
    monkeypatch.setattr(github_auth.shutil, "which", lambda name: None)
    github_auth.clear_github_token_cache()
    yield
    github_auth.clear_github_token_cache()


def test_github_token_environment_precedence(tmp_path, monkeypatch):
    credentials = tmp_path / "credentials.yaml"
    credentials.write_text("github:\n  token: file-token\n", encoding="utf-8")
    monkeypatch.setenv("GH_TOKEN", " gh-token ")
    monkeypatch.setenv("GITHUB_TOKEN", " github-token ")

    assert load_github_token(credentials_path=credentials) == "github-token"


def test_github_token_falls_back_to_gh_token(tmp_path, monkeypatch):
    credentials = tmp_path / "credentials.yaml"
    credentials.write_text("github:\n  token: file-token\n", encoding="utf-8")
    monkeypatch.setenv("GITHUB_TOKEN", "  ")
    monkeypatch.setenv("GH_TOKEN", " gh-token ")

    assert load_github_token(credentials_path=credentials) == "gh-token"


def test_github_token_falls_back_to_credentials_file(tmp_path):
    credentials = tmp_path / "credentials.yaml"
    credentials.write_text("github:\n  token: ' saved-token '\n", encoding="utf-8")

    assert load_github_token(credentials_path=credentials) == "saved-token"


def test_github_credentials_path_override(tmp_path, monkeypatch):
    credentials = tmp_path / "isolated.yaml"
    credentials.write_text("github:\n  token: override-token\n", encoding="utf-8")
    monkeypatch.setenv("XENON_CREDENTIALS_PATH", str(credentials))

    assert load_github_token() == "override-token"


@pytest.mark.parametrize(
    "content",
    [
        "",
        "[not, a, mapping]\n",
        "github: []\n",
        "github:\n  token: 123\n",
        "github:\n  token: '   '\n",
        "github: [unterminated\n",
        "github:\n  token: |\n    first\n    second\n",
    ],
)
def test_invalid_github_credentials_are_ignored(tmp_path, content):
    credentials = tmp_path / "credentials.yaml"
    credentials.write_text(content, encoding="utf-8")

    assert load_github_token(credentials_path=credentials) == ""


def test_github_headers_and_clone_auth_use_saved_token(tmp_path, monkeypatch):
    credentials = tmp_path / "credentials.yaml"
    credentials.write_text("github:\n  token: saved-token\n", encoding="utf-8")
    monkeypatch.setenv("XENON_CREDENTIALS_PATH", str(credentials))
    monkeypatch.delenv("GIT_CONFIG_COUNT", raising=False)

    assert ToolNode._github_headers()["Authorization"] == "Bearer saved-token"
    git_env = ToolNode._git_auth_env()
    basic = base64.b64encode(b"x-access-token:saved-token").decode("ascii")
    assert git_env["GIT_CONFIG_VALUE_0"] == f"Authorization: basic {basic}"


def test_web_fetch_uses_saved_token_for_github_api(tmp_path, monkeypatch):
    credentials = tmp_path / "credentials.yaml"
    credentials.write_text("github:\n  token: saved-token\n", encoding="utf-8")
    monkeypatch.setenv("XENON_CREDENTIALS_PATH", str(credentials))
    response = httpx.Response(
        200,
        text='{"ok": true}',
        headers={"content-type": "application/json"},
        request=httpx.Request("GET", "https://api.github.com/rate_limit"),
    )
    requests = []

    monkeypatch.setattr(
        tool_module,
        "_create_http_client",
        lambda **_kwargs: _mock_network_client([response], requests),
    )
    monkeypatch.setattr(tool_module, "_ssrf_check_url", lambda _url: (True, ""))
    monkeypatch.setattr(
        "xenon.nodes.network_security.resolve_host_ips",
        lambda _host: ["93.184.216.34"],
    )

    result = ToolNode(
        "web",
        action_type="web_fetch",
        url="https://api.github.com/rate_limit",
    ).execute(AgentContext())

    assert result["success"] is True
    assert requests[0][1]["authorization"] == "Bearer saved-token"
    assert "saved-token" not in str(result)


def test_skill_import_curl_keeps_saved_token_out_of_arguments(tmp_path, monkeypatch):
    credentials = tmp_path / "credentials.yaml"
    credentials.write_text("github:\n  token: saved-token\n", encoding="utf-8")
    monkeypatch.setenv("XENON_CREDENTIALS_PATH", str(credentials))
    captured = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        return SimpleNamespace(returncode=0, stdout="[]", stderr="")

    monkeypatch.setattr(skill_commands.subprocess, "run", fake_run)

    skill_commands._github_curl_get("https://api.github.com/repos/owner/repo/contents")

    assert "saved-token" not in " ".join(captured["command"])
    assert captured["command"][-2:] == [
        "@-",
        "https://api.github.com/repos/owner/repo/contents",
    ]
    assert captured["kwargs"]["input"] == "Authorization: Bearer saved-token\n"


def test_auth_helper_does_not_report_token_on_invalid_config(
    tmp_path,
    caplog,
    monkeypatch,
):
    credentials = tmp_path / "credentials.yaml"
    secret = "should-never-be-reported"
    credentials.write_text(f"github: [\n  {secret}\n", encoding="utf-8")
    monkeypatch.setenv("XENON_CREDENTIALS_PATH", str(credentials))

    assert load_github_token(credentials_path=credentials) == ""
    assert secret not in caplog.text
    assert github_auth_headers() == {}


def _redirect_response(
    url: str, location: str, status_code: int = 302
) -> httpx.Response:
    return httpx.Response(
        status_code,
        headers={"location": location},
        request=httpx.Request("GET", url),
    )


def _ok_response(url: str) -> httpx.Response:
    return httpx.Response(
        200,
        text="ok",
        headers={"content-type": "text/plain"},
        request=httpx.Request("GET", url),
    )


def _mock_network_client(responses, seen):
    def respond(request):
        seen.append((request.headers.get("host", ""), dict(request.headers)))
        response = responses.pop(0)
        return httpx.Response(
            response.status_code,
            headers=response.headers,
            stream=httpx.ByteStream(response.content),
            request=request,
        )

    return httpx.Client(transport=httpx.MockTransport(respond), trust_env=False)


def test_web_fetch_strips_github_token_on_cross_origin_redirect(tmp_path, monkeypatch):
    credentials = tmp_path / "credentials.yaml"
    credentials.write_text("github:\n  token: saved-token\n", encoding="utf-8")
    monkeypatch.setenv("XENON_CREDENTIALS_PATH", str(credentials))
    responses = [
        _redirect_response(
            "https://api.github.com/repos/owner/repo/zipball",
            "https://objects.example.com/archive.zip",
        ),
        _ok_response("https://objects.example.com/archive.zip"),
    ]
    seen: list[tuple[str, dict[str, str]]] = []

    monkeypatch.setattr(
        tool_module,
        "_create_http_client",
        lambda **_kwargs: _mock_network_client(responses, seen),
    )
    monkeypatch.setattr(tool_module, "_ssrf_check_url", lambda _url: (True, ""))
    monkeypatch.setattr(
        "xenon.nodes.network_security.resolve_host_ips",
        lambda _host: ["93.184.216.34"],
    )

    result = ToolNode(
        "web",
        action_type="web_fetch",
        url="https://api.github.com/repos/owner/repo/zipball",
    ).execute(AgentContext())

    assert result["success"] is True
    assert seen[0][1]["authorization"] == "Bearer saved-token"
    assert "authorization" not in seen[1][1]


@pytest.mark.parametrize(
    ("start_url", "location"),
    [
        ("https://api.github.com/a", "https://other.example.com/b"),
        ("https://api.github.com/a", "http://api.github.com/b"),
        ("https://api.github.com/a", "https://api.github.com:8443/b"),
        ("http://example.net:8000/a", "http://example.net:9000/b"),
        ("https://api.github.com/a", "https://api.github.com./b"),
    ],
)
def test_fetch_with_redirect_check_strips_sensitive_headers_cross_origin(
    start_url, location, monkeypatch
):
    from xenon.nodes.network_security import fetch_with_redirect_check

    target = str(httpx.URL(start_url).join(location))
    responses = [_redirect_response(start_url, location), _ok_response(target)]
    seen: list[tuple[str, dict[str, str]]] = []

    monkeypatch.setattr(
        "xenon.nodes.network_security.resolve_host_ips",
        lambda _host: ["93.184.216.34"],
    )

    caller_headers = {
        "authorization": "Bearer secret",
        "Proxy-Authorization": "Basic cHJveHk=",
        "COOKIE": "session=abc",
        "User-Agent": "Xenon/test",
    }

    resp = fetch_with_redirect_check(
        _mock_network_client(responses, seen),
        start_url,
        headers=caller_headers,
        check_url=lambda _url: (True, ""),
    )

    assert resp.status_code == 200
    assert len(seen) == 2
    first_headers = {key.lower(): value for key, value in seen[0][1].items()}
    second_headers = {key.lower(): value for key, value in seen[1][1].items()}
    for key, value in caller_headers.items():
        assert first_headers[key.lower()] == value
    assert second_headers["user-agent"] == "Xenon/test"
    assert "authorization" not in second_headers
    assert "proxy-authorization" not in second_headers
    assert "cookie" not in second_headers
    # Must not mutate the caller's dict.
    assert "authorization" in caller_headers
    assert "Proxy-Authorization" in caller_headers
    assert "COOKIE" in caller_headers


@pytest.mark.parametrize(
    ("start_url", "location"),
    [
        ("https://api.github.com/a", "/b"),
        ("https://api.github.com/a", "https://api.github.com:443/b"),
        ("https://api.github.com:443/a", "HTTPS://API.GITHUB.COM/b"),
        ("http://example.com/a", "http://example.com:80/b"),
        ("http://example.net:8000/a", "/b"),
    ],
)
def test_fetch_with_redirect_check_preserves_sensitive_headers_same_origin(
    start_url, location, monkeypatch
):
    from xenon.nodes.network_security import fetch_with_redirect_check

    target = str(httpx.URL(start_url).join(location))
    responses = [_redirect_response(start_url, location), _ok_response(target)]
    seen: list[tuple[str, dict[str, str]]] = []

    monkeypatch.setattr(
        "xenon.nodes.network_security.resolve_host_ips",
        lambda _host: ["93.184.216.34"],
    )

    headers = {
        "Authorization": "Bearer secret",
        "Proxy-Authorization": "Basic cHJveHk=",
        "Cookie": "session=abc",
        "User-Agent": "Xenon/test",
    }

    resp = fetch_with_redirect_check(
        _mock_network_client(responses, seen),
        start_url,
        headers=headers,
        check_url=lambda _url: (True, ""),
    )

    assert resp.status_code == 200
    same_origin_headers = {k.lower(): v for k, v in seen[1][1].items()}
    assert all(same_origin_headers[k.lower()] == v for k, v in headers.items())


def test_fetch_with_redirect_check_does_not_restore_headers_on_bounce_back(monkeypatch):
    from xenon.nodes.network_security import fetch_with_redirect_check

    responses = [
        _redirect_response("https://api.github.com/a", "/a2"),
        _redirect_response("https://api.github.com/a2", "https://other.example.com/b"),
        _redirect_response("https://other.example.com/b", "https://api.github.com/c"),
        _ok_response("https://api.github.com/c"),
    ]
    seen: list[tuple[str, dict[str, str]]] = []

    monkeypatch.setattr(
        "xenon.nodes.network_security.resolve_host_ips",
        lambda _host: ["93.184.216.34"],
    )

    headers = {
        "Authorization": "Bearer secret",
        "Cookie": "session=abc",
        "Accept": "application/json",
    }

    resp = fetch_with_redirect_check(
        _mock_network_client(responses, seen),
        "https://api.github.com/a",
        headers=headers,
        check_url=lambda _url: (True, ""),
    )

    assert resp.status_code == 200
    assert "authorization" in seen[0][1] and "cookie" in seen[0][1]
    assert "authorization" in seen[1][1] and "cookie" in seen[1][1]
    assert "authorization" not in seen[2][1] and "cookie" not in seen[2][1]
    assert "authorization" not in seen[3][1] and "cookie" not in seen[3][1]
