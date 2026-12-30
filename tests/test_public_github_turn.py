"""Exercise the interactive read-only entry without MCP, a Git repo or model."""

from types import SimpleNamespace

import httpx
import pytest

from xenon.catalog import github_public
from xenon.catalog.github_public import fetch, overview
from xenon.frontend.host import _targets_for
from xenon.ledger.store import Ledger
from xenon.repl.execution_policy import ExecutionLevel
from xenon.repl.model_registry import ModelRegistry
from xenon.repl.runtime_adapter import RuntimeAdapter, _result_summary

TASK = (
    "https://github.com/xianyu-sheng 看一下这个人的GitHub个人主页，并给我一份简洁报告"
)
URL = "https://api.github.com/users/xianyu-sheng"


def run(tmp_path, monkeypatch, reply, task=TASK, approve=True):
    registry = ModelRegistry()
    registry.add_model("test/fake", "fake")
    prompts = []
    calls = []
    wire_targets = []

    def confirm(tool, params, risk, **kwargs):
        prompts.append(_targets_for(tool, params))
        return approve, "" if approve else "denied"

    def respond(request):
        wire_targets.append((request.url.host, request.headers.get("host")))
        calls.append(f"https://{request.headers['host']}{request.url.path}")
        if isinstance(reply, Exception):
            raise reply
        return httpx.Response(
            reply.status_code,
            headers=reply.headers,
            stream=httpx.ByteStream(reply.content),
            request=request,
        )

    monkeypatch.setattr(
        github_public,
        "_create_http_client",
        lambda **kwargs: httpx.Client(
            transport=httpx.MockTransport(respond), trust_env=False, **kwargs
        ),
    )
    monkeypatch.setattr(
        "xenon.nodes.network_security.resolve_host_ips",
        lambda _host: ["93.184.216.34"],
    )
    repl = SimpleNamespace(
        registry=registry,
        project_ctx=SimpleNamespace(root=tmp_path),
        _confirm_tool=confirm,
    )
    adapter = RuntimeAdapter.from_repl(
        repl,
        model_ids=["test/fake"],
        level=ExecutionLevel.READ_ONLY,
        ledger_dir=tmp_path / "ledger",
        client=lambda *a, **kw: pytest.fail("unexpected model call"),
    )
    r = adapter.run(task)
    assert len(prompts) == 1
    assert calls == (prompts[0] if approve else [])
    assert wire_targets == ([("93.184.216.34", "api.github.com")] if approve else [])
    receipts = [
        e.payload["receipt"]
        for e in Ledger.open(r.ledger_path).read()
        if e.kind.value == "tool_receipt"
    ]
    assert [x["tool"] for x in receipts] == (
        ["github_public_overview"] if approve else []
    )
    return (
        r.result,
        prompts[0],
        receipts,
        _result_summary(r.result, ledger_path=r.ledger_path),
    )


def test_profile(tmp_path, monkeypatch):
    result, targets, receipts, _ = run(
        tmp_path,
        monkeypatch,
        httpx.Response(
            200,
            json={
                "login": "xianyu-sheng",
                "followers": 0,
                "bio": "![logo](https://example.com)\x1b[0m",
                "email": "private@example.com",
            },
        ),
    )
    assert targets == [URL]
    assert result.accepted
    assert "![" not in result.answer and "\x1b" not in result.answer
    assert "关注者: 0" in result.answer
    assert "https://github.com/xianyu-sheng" in result.answer
    assert "private@example.com" not in str(receipts)
    assert receipts[0]["effects"][0]["url"] == URL


def test_repo(tmp_path, monkeypatch):
    result, targets, _, _ = run(
        tmp_path,
        monkeypatch,
        httpx.Response(200, json={"full_name": "example/demo", "language": "Python"}),
        "Summarize https://github.com/example/demo",
    )
    assert targets == ["https://api.github.com/repos/example/demo"]
    assert "Language: Python" in result.answer


def test_refused(tmp_path, monkeypatch):
    result, targets, _, _ = run(tmp_path, monkeypatch, None, approve=False)
    assert targets == [URL]
    assert result.phase.value == "blocked"


@pytest.mark.parametrize(
    "response,detail",
    [
        (httpx.Response(200, content=b"bad"), "解析"),
        (httpx.Response(404), "404"),
        (httpx.Response(429), "429"),
        (httpx.Response(302), "302"),
        (httpx.TimeoutException("timeout"), "超时"),
        (httpx.Response(200, json={"login": "someone"}), "mismatch"),
    ],
)
def test_error(tmp_path, monkeypatch, response, detail):
    result, _, _, summary = run(tmp_path, monkeypatch, response)
    assert not result.accepted
    assert detail in summary and "关注者" not in summary


@pytest.mark.parametrize(
    "text",
    [
        TASK + " 并写入 report.md",
        "不要" + TASK,
        TASK + " https://example.com",
        "Summarize https://github.com.example.org/a",
        "Summarize https://github.com/a/b/issues",
        "Summarize https://github.com/settings",
        "https://github.com/a",
        "看 https://github.com/a?auth=1",
    ],
)
def test_does_not_replace_other_tasks(text):
    assert overview(text) is None


def test_endpoint_bound(monkeypatch):
    monkeypatch.setattr(
        github_public,
        "_create_http_client",
        lambda **_kwargs: pytest.fail("unexpected request"),
    )
    assert not fetch("https://example.com/users/test").success


def test_chinese_without_spaces():
    assert overview("帮我看看https://github.com/example这个人的主页") is not None


def test_without_approval_channel(tmp_path, monkeypatch):
    from xenon.repl.runtime_adapter import ModelConfig, PermissionMode

    monkeypatch.setattr(
        github_public,
        "_create_http_client",
        lambda **_kwargs: pytest.fail("unapproved read"),
    )
    adapter = RuntimeAdapter(
        workspace=tmp_path,
        ledger_dir=tmp_path / "ledger",
        model_config=ModelConfig("test/fake"),
        permission=PermissionMode.READ_ONLY,
    )
    assert not adapter.run(TASK).result.accepted
