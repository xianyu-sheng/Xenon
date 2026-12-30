"""MCP server: protocol shape, permission ceiling, workspace fence, evidence."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

import xenon.kernel  # noqa: F401 — ledger<->kernel import cycle
from xenon.mcp.server import PROTOCOL_VERSION, McpServer, ToolError


def _server(**kwargs) -> McpServer:
    base = {"workspace": ".", "permission": "read-only"}
    base.update(kwargs)
    return McpServer(**base)


def _call(server: McpServer, name: str, arguments: dict) -> dict:
    return server.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
    )


def _text(response: dict) -> str:
    return response["result"]["content"][0]["text"]


def test_initialize_negotiates_a_known_protocol() -> None:
    server = _server()

    response = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 0,
            "method": "initialize",
            "params": {"protocolVersion": "2024-11-05", "capabilities": {}},
        }
    )

    assert response["result"]["protocolVersion"] == "2024-11-05"
    assert response["result"]["serverInfo"]["name"] == "xenon"


def test_an_unknown_protocol_falls_back_to_ours() -> None:
    response = _server().handle(
        {
            "jsonrpc": "2.0",
            "id": 0,
            "method": "initialize",
            "params": {"protocolVersion": "1999-01-01"},
        }
    )

    assert response["result"]["protocolVersion"] == PROTOCOL_VERSION


def test_notifications_get_no_response() -> None:
    assert _server().handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None


def test_tools_list_advertises_the_verification_surface() -> None:
    response = _server().handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})

    names = {tool["name"] for tool in response["result"]["tools"]}
    # One sentence each, and every one of them is about *checking*, not doing:
    # verify (in flight) / evidence (read back) / blocking reason (why not) /
    # audit (someone else's log).  `xenon_run_task` stays as an opt-in extra.
    assert names == {
        "xenon_verify",
        "xenon_evidence",
        "xenon_blocking_reason",
        "xenon_audit",
        "xenon_run_task",
    }
    for tool in response["result"]["tools"]:
        assert tool["inputSchema"]["type"] == "object"


def test_an_unknown_method_is_a_protocol_error() -> None:
    response = _server().handle({"jsonrpc": "2.0", "id": 7, "method": "nope"})

    assert response["error"]["code"] == -32601


def test_an_unknown_tool_is_tool_error_content() -> None:
    response = _call(_server(), "nope", {})

    assert response["result"]["isError"] is True


def test_a_call_cannot_raise_the_permission_ceiling(tmp_path: Path) -> None:
    server = _server(workspace=str(tmp_path), permission="read-only")

    with pytest.raises(ToolError, match="exceeds the server ceiling"):
        server._permission_for("bypass")


def test_a_call_may_lower_the_ceiling(tmp_path: Path) -> None:
    server = _server(workspace=str(tmp_path), permission="auto-edit")

    assert server._permission_for("read-only") == "read-only"


def test_workspace_must_stay_inside_the_server_root(tmp_path: Path) -> None:
    root = tmp_path / "root"
    outside = tmp_path / "elsewhere"
    root.mkdir()
    outside.mkdir()
    server = _server(workspace=str(root))

    with pytest.raises(ToolError, match="escapes the server root"):
        server._workspace_for(str(outside))

    permissive = _server(workspace=str(root), allow_any_workspace=True)
    assert permissive._workspace_for(str(outside)) == outside.resolve()


def test_run_task_returns_the_ledger_and_evidence(tmp_path: Path, monkeypatch) -> None:
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("", encoding="utf-8")

    class _Run:
        ledger_path = ledger
        result = types.SimpleNamespace(
            task_id="t-1",
            phase=types.SimpleNamespace(value="finalized"),
            accepted=True,
            evidence_status=types.SimpleNamespace(value="verified"),
            answer="done",
            stop_signal="",
            debt=(),
        )

    import xenon.harness.llm as llm_mod
    import xenon.harness.runner as runner_mod
    import xenon.repl.system_config as config_mod
    import xenon.sandbox.backends as sandbox_mod

    monkeypatch.setattr(
        llm_mod, "resolve_model_config", lambda *_a, **_k: types.SimpleNamespace(model_id="m")
    )
    monkeypatch.setattr(llm_mod, "build_llm_loop_strategy", lambda *_a, **_k: object())
    monkeypatch.setattr(runner_mod, "run_task", lambda objective, **kwargs: _Run())
    monkeypatch.setattr(
        config_mod,
        "get_config",
        lambda: types.SimpleNamespace(sandbox=object()),
    )
    monkeypatch.setattr(sandbox_mod, "spec_from_config", lambda _cfg: object())
    monkeypatch.setattr(sandbox_mod, "build_runtime", lambda *_a, **_k: None)

    server = _server(workspace=str(tmp_path), permission="read-only")
    payload = json.loads(_text(_call(server, "xenon_run_task", {"objective": "do it"})))

    assert payload["task_id"] == "t-1"
    assert payload["evidence"] == "verified"
    assert payload["ledger"] == str(ledger)


def test_run_task_requires_an_objective(tmp_path: Path) -> None:
    server = _server(workspace=str(tmp_path))

    with pytest.raises(ToolError, match="objective is required"):
        server.dispatch("xenon_run_task", {})


def test_evidence_reads_a_real_ledger(tmp_path: Path) -> None:
    from xenon.ledger.events import EventKind, EventSource
    from xenon.ledger.store import Ledger

    path = tmp_path / "task.jsonl"
    ledger = Ledger(path, "t")
    ledger.append(EventKind.TASK_STARTED, EventSource.RUNTIME, {"objective": "o"})
    ledger.append(
        EventKind.STATE_TRANSITION,
        EventSource.RUNTIME,
        {"from": "running", "to": "finalized"},
    )
    ledger.append(
        EventKind.FINALIZED,
        EventSource.RUNTIME,
        {"evidence_status": "unverified", "answer": "ok"},
    )

    server = _server(workspace=str(tmp_path))
    report = json.loads(
        _text(_call(server, "xenon_evidence", {"ledger": str(path)}))
    )

    assert report["task"]["id"] == "t"
    assert report["status"]["phase"] in {"finalized", "audited"}
    # #441: 一份 ledger = 一轮任务。返回体必须先说清 scope，否则调用方会把它
    # 读成「整个会话」，既觉得信息太多，又以为别的轮次丢了。
    scope = report["scope"]
    assert scope["kind"] == "task"
    assert scope["task_id"] == "t"
    assert scope["events"] == report["integrity"]["events"] > 0
    assert "one task" in scope["note"].lower()


def _write_edit_transcript(transcript: Path, target: Path) -> None:
    transcript.write_text(
        json.dumps(
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "name": "Edit",
                            "input": {"file_path": str(target)},
                        }
                    ]
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )


def test_audit_reads_a_transcript(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "calc.py").write_text("x", encoding="utf-8")
    logs = tmp_path / "logs"
    logs.mkdir()
    transcript = logs / "session.jsonl"
    _write_edit_transcript(transcript, workspace / "calc.py")

    server = _server(workspace=str(workspace), ledger_dir=str(logs))
    report = json.loads(
        _text(_call(server, "xenon_audit", {"transcript": str(transcript)}))
    )

    assert report["schema"]
    assert report["claims"][0]["target"] == "calc.py"


@pytest.mark.parametrize(
    ("scenario", "exit_code", "evidence", "claim_status", "bucket"),
    [
        ("changed", 0, "verified", "bound", "verified_paths"),
        ("unchanged", 1, "contradicted", "contradicted", "unverified_paths"),
        ("outside", 0, "unverified", "out_of_scope", "out_of_scope_paths"),
    ],
)
def test_strict_cli_and_mcp_audit_path_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    scenario: str,
    exit_code: int,
    evidence: str,
    claim_status: str,
    bucket: str,
) -> None:
    from xenon.main import cli

    workspace = tmp_path / "ws"
    workspace.mkdir()

    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false",
             "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", *args],
            cwd=workspace,
            text=True,
        ).strip()

    git("init", "-q", "--template=")
    tracked = workspace / "calc.py"
    tracked.write_text("x = 1\n", encoding="utf-8")
    git("add", "calc.py")
    git("commit", "-qm", "Baseline")
    base = git("rev-parse", "HEAD")
    if scenario == "changed":
        # A clean worktree makes ignoring the explicit base observable.
        tracked.write_text("x = 2\n", encoding="utf-8")
        git("commit", "-qam", "Edit calc.py")

    target = tmp_path / "outside.py" if scenario == "outside" else tracked
    expected_path = str(target) if scenario == "outside" else tracked.name
    logs = tmp_path / "logs"
    logs.mkdir()
    transcript = logs / "session.jsonl"
    _write_edit_transcript(transcript, target)
    monkeypatch.setattr(sys, "argv", [
        "xenon", "audit-external", str(transcript), "--workspace", str(workspace),
        "--base", base, "--strict", "--json",
    ])
    with pytest.raises(SystemExit) as exited:
        cli()
    assert exited.value.code == exit_code
    cli_report = json.loads(capsys.readouterr().out)

    server = _server(workspace=str(workspace), ledger_dir=str(logs))
    response = _call(server, "xenon_audit", {"transcript": str(transcript), "base": base})
    mcp_report = json.loads(_text(response))

    for source, report in (("CLI", cli_report), ("MCP", mcp_report)):
        status = report["status"]
        assert status["evidence_status"] == evidence, source
        assert status["verification_scope"] == "file_path", source
        assert status["answer_verified"] is False, source
        (claim,) = report["claims"]
        assert (claim["target"], claim["status"]) == (expected_path, claim_status), source
        for key in ("verified_paths", "unverified_paths", "out_of_scope_paths"):
            assert report["delivery"][key] == ([expected_path] if key == bucket else []), source


def test_stdout_carries_only_protocol_lines(monkeypatch) -> None:
    from xenon.mcp import server as server_mod

    requests = "\n".join(
        [
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
        ]
    )
    stdin = io.StringIO(requests + "\n")
    stdout = io.StringIO()
    stderr = io.StringIO()
    monkeypatch.setattr(server_mod.sys, "stdin", stdin)
    monkeypatch.setattr(server_mod.sys, "stdout", stdout)
    monkeypatch.setattr(server_mod.sys, "stderr", stderr)

    assert server_mod.serve(workspace=".") == 0

    lines = [line for line in stdout.getvalue().splitlines() if line.strip()]
    assert len(lines) == 2
    assert all(json.loads(line)["jsonrpc"] == "2.0" for line in lines)


def test_server_discover_answers_without_a_session() -> None:
    """#426: a client may probe before `initialize`; nothing may be created."""

    server = _server()

    response = server.handle(
        {
            "jsonrpc": "2.0",
            "id": "probe-1",
            "method": "server/discover",
            "params": {
                "_meta": {
                    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
                    "io.modelcontextprotocol/clientInfo": {"name": "claude-code"},
                }
            },
        }
    )

    result = response["result"]
    assert result["protocolVersion"] == PROTOCOL_VERSION
    assert "2025-11-25" in result["supportedProtocolVersions"]
    assert result["capabilities"]["tools"] == {"listChanged": False}
    assert result["serverInfo"]["name"] == "xenon"
    # The probe asked for a version we do not implement: say which one, do not
    # silently pretend we speak it.
    assert result["requestedProtocolVersion"] == "2026-07-28"
    assert "ledger" in result["instructions"]
    # `initialize` is the only place most clients read instructions from, so it
    # has to say *when* to call these tools, not just what they are.  A model
    # that knows Xenon exists but not when to reach for it leaves it unused.
    instructions = result["instructions"]
    assert "xenon_verify" in instructions
    assert "out_of_scope" in instructions
    assert "xenon_blocking_reason" in instructions


def test_discover_does_not_leak_unsupported_capabilities() -> None:
    result = _server().handle(
        {"jsonrpc": "2.0", "id": 1, "method": "server/discover", "params": {}}
    )["result"]

    # Only what has a handler; a client that wants resources must be told "no"
    # by the capability list rather than by an error mid-session.
    assert set(result["capabilities"]) == {"tools"}
    assert "requestedProtocolVersion" not in result


def test_the_newest_protocol_is_negotiable() -> None:
    response = _server().handle(
        {
            "jsonrpc": "2.0",
            "id": 0,
            "method": "initialize",
            "params": {"protocolVersion": "2025-11-25"},
        }
    )

    assert response["result"]["protocolVersion"] == "2025-11-25"
    assert response["result"]["capabilities"] == {
        "tools": {"listChanged": False}
    }


# ── xenon_verify: the in-flight question ("are these claims real?") ───────────


def _repo(tmp_path: Path, *, dirty: tuple[str, ...] = ()) -> Path:
    """A real git repository: the probe under test is the real one."""

    import subprocess

    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "base.py").write_text("x = 1", encoding="utf-8")
    run = ["git", "-c", "user.email=a@b", "-c", "user.name=t"]
    subprocess.run([*run, "init", "-q"], cwd=str(workspace), check=True)
    subprocess.run([*run, "add", "-A"], cwd=str(workspace), check=True, capture_output=True)
    subprocess.run(
        [*run, "commit", "-qm", "baseline"], cwd=str(workspace), check=True, capture_output=True
    )
    for name in dirty:
        (workspace / name).write_text("changed", encoding="utf-8")
    return workspace


def _verify(workspace: Path, arguments: dict) -> dict:
    response = _call(
        _server(workspace=str(workspace), allow_any_workspace=True),
        "xenon_verify",
        arguments,
    )
    assert response["result"]["isError"] is False, response
    return json.loads(response["result"]["content"][0]["text"])


def test_verify_answers_per_claim(tmp_path: Path) -> None:
    workspace = _repo(tmp_path, dirty=("real.py",))

    payload = _verify(
        workspace,
        {
            "claims": [
                {"kind": "file_changed", "target": "real.py"},
                {"kind": "file_created", "target": "claimed.py"},
                {"target": str(tmp_path / "elsewhere" / "x.py")},
            ],
            "commands": ["pytest -q"],
        },
    )

    verdicts = {item["path"]: item["verdict"] for item in payload["claims"]}
    assert verdicts["real.py"] == "matched"
    assert verdicts["claimed.py"] == "contradicted"
    # Out of scope is its own answer: "I cannot check" is not "you lied".
    assert verdicts[str(tmp_path / "elsewhere" / "x.py")] == "out_of_scope"
    assert payload["verdict"] == "contradicted"
    # A command with no receipt is echoed back, never counted as verified.
    assert payload["commands_not_verified"] == ["pytest -q"]
    assert json.loads(json.dumps(payload))


def test_verify_path_match_does_not_verify_answer(tmp_path: Path) -> None:
    workspace = _repo(tmp_path)
    (workspace / "base.py").write_text("x = 1\n# comment only\n", encoding="utf-8")
    payload = _verify(workspace, {"claims": [{"kind": "file_changed", "target": "base.py"}]})
    assert payload["verdict"] == "verified"
    assert payload["verification_scope"] == "file_path"
    for key in ("content_verified", "behavior_verified", "answer_verified"):
        assert payload[key] is False


def test_verify_kinds_are_plain_values(tmp_path: Path) -> None:
    """A caller consuming JSON must not have to know Python enum names."""

    workspace = _repo(tmp_path)

    payload = _verify(workspace, {"claims": [{"kind": "file_created", "target": "a.py"}]})

    assert [item["kind"] for item in payload["claims"]] == ["file_created"]


def test_verify_says_when_it_has_no_baseline(tmp_path: Path) -> None:
    workspace = _repo(tmp_path, dirty=("a.py",))

    payload = _verify(workspace, {"claims": [{"kind": "file_changed", "target": "a.py"}]})

    # With no baseline only uncommitted changes are compared, and it must say
    # so: a caller that committed its work would otherwise be called a liar.
    assert any("没有基线" in note for note in payload["notes"])
    assert payload["claims"][0]["verdict"] == "matched"



def test_verify_needs_claims(tmp_path: Path) -> None:
    server = _server(workspace=str(_repo(tmp_path)))

    response = _call(server, "xenon_verify", {"claims": []})

    assert response["result"]["isError"] is True
    assert "non-empty" in response["result"]["content"][0]["text"]


def test_verify_rejects_a_bad_kind(tmp_path: Path) -> None:
    server = _server(workspace=str(_repo(tmp_path)))

    response = _call(
        server, "xenon_verify", {"claims": [{"kind": "nonsense", "target": "a.py"}]}
    )

    assert response["result"]["isError"] is True
    assert "file_created" in response["result"]["content"][0]["text"]


def test_verify_stays_inside_the_server_workspace(tmp_path: Path) -> None:
    server = _server(workspace=str(_repo(tmp_path)))

    response = _call(
        server,
        "xenon_verify",
        {
            "workspace": str(tmp_path.parent),
            "claims": [{"target": "a.py"}],
        },
    )

    assert response["result"]["isError"] is True
    assert "escapes" in response["result"]["content"][0]["text"]


# ── xenon_blocking_reason: why a finished run stopped ────────────────────────


def test_blocking_reason_returns_the_why_payload(tmp_path: Path) -> None:
    from xenon.ledger.events import EventKind, EventSource
    from xenon.ledger.store import Ledger

    path = tmp_path / "task-1.jsonl"
    ledger = Ledger(path, "task-1")
    ledger.append(
        EventKind.TOOL_INTERRUPTED,
        EventSource.RUNTIME,
        {"tool": "bash", "call_id": "c1"},
    )
    server = _server(workspace=str(tmp_path))

    response = _call(server, "xenon_blocking_reason", {"ledger": str(path)})

    assert response["result"]["isError"] is False
    payload = json.loads(response["result"]["content"][0]["text"])
    assert payload["status"] == "not delivered"
    assert "outcome=unknown" in payload["facts"][0]["text"]


def test_blocking_reason_on_an_empty_ledger_is_an_error(tmp_path: Path) -> None:
    path = tmp_path / "empty.jsonl"
    path.write_text("", encoding="utf-8")
    server = _server(workspace=str(tmp_path))

    response = _call(server, "xenon_blocking_reason", {"ledger": str(path)})

    assert response["result"]["isError"] is True
    assert "empty" in response["result"]["content"][0]["text"]


# ── the caller thinks in workspace-relative paths ───────────────────────────


def _ledger_file(tmp_path: Path, name: str = "task.jsonl"):
    from xenon.ledger.events import EventKind, EventSource
    from xenon.ledger.store import Ledger

    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    ledger = Ledger(path, "t")
    ledger.append(EventKind.TASK_STARTED, EventSource.RUNTIME, {"objective": "o"})
    ledger.append(
        EventKind.FINALIZED, EventSource.RUNTIME, {"evidence_status": "unverified"}
    )
    return path


def test_evidence_accepts_a_workspace_relative_ledger(tmp_path: Path, monkeypatch) -> None:
    """The path ``xenon_run_task`` returned is relative to the workspace.

    Resolving it against the server process' cwd answered "ledger not found" for
    a file that exists — a false statement, not a bad error message.  A caller
    then retries blindly, because the error never said where we looked.
    """

    path = _ledger_file(tmp_path / "docs")
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    monkeypatch.chdir(outside)
    server = _server(workspace=str(tmp_path))

    report = json.loads(
        _text(_call(server, "xenon_evidence", {"ledger": "docs/task.jsonl"}))
    )

    assert report["task"]["id"] == "t"
    assert path.is_file()


def test_blocking_reason_accepts_a_workspace_relative_ledger(
    tmp_path: Path, monkeypatch
) -> None:
    _ledger_file(tmp_path)
    monkeypatch.chdir(tmp_path.parent)
    server = _server(workspace=str(tmp_path))

    payload = json.loads(
        _text(_call(server, "xenon_blocking_reason", {"ledger": "task.jsonl"}))
    )

    assert payload["status"] in {"delivered", "not delivered"}


def test_audit_accepts_a_workspace_relative_transcript(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "calc.py").write_text("x", encoding="utf-8")
    transcript = workspace / "session.jsonl"
    transcript.write_text(
        json.dumps(
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "name": "Edit",
                            "input": {"file_path": str(workspace / "calc.py")},
                        }
                    ]
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    server = _server(workspace=str(workspace))

    payload = json.loads(
        _text(_call(server, "xenon_audit", {"transcript": "session.jsonl"}))
    )

    assert payload["claims"][0]["target"] == "calc.py"


def test_mcp_inputs_stay_within_the_configured_roots(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    logs = tmp_path / "logs"
    logs.mkdir()
    outside = _ledger_with(tmp_path, "outside.jsonl", delivered=True)
    monkeypatch.chdir(outside.parent)
    server = _server(workspace=str(root), ledger_dir=str(logs))
    for tool, args in (
        ("xenon_evidence", {"ledger": str(outside)}),
        ("xenon_blocking_reason", {"ledger": outside.name}),
        ("xenon_audit", {"transcript": str(outside)}),
        ("xenon_evidence", {"scope": "session", "ledger_dir": str(outside.parent)}),
    ):
        assert _call(server, tool, args)["result"]["isError"] is True
    assert not _call(
        _server(workspace=str(root), allow_any_workspace=True),
        "xenon_evidence", {"ledger": str(outside)},
    )["result"].get("isError")
    (logs / outside.name).write_bytes(outside.read_bytes())
    assert not _call(server, "xenon_evidence", {"ledger": outside.name})["result"].get("isError")
    try:
        (root / "linked.jsonl").symlink_to(outside)
    except OSError:
        return  # Windows may not grant symlink creation.
    assert _call(server, "xenon_evidence", {"ledger": "linked.jsonl"})["result"]["isError"]
    session = {"scope": "session", "ledger_dir": str(root)}
    assert not json.loads(_text(_call(server, "xenon_evidence", session)))["turns"]


def test_a_missing_file_error_says_where_it_looked(tmp_path: Path) -> None:
    server = _server(workspace=str(tmp_path))

    response = _call(server, "xenon_evidence", {"ledger": "docs/nope.jsonl"})

    text = _text(response)
    assert response["result"]["isError"] is True
    # Both candidates, so the caller can tell "wrong directory" from "no file".
    assert str(tmp_path / "docs" / "nope.jsonl") in text
    assert " or " in text


# ── a claim that could not have been checked is not an accusation ───────────


def test_verify_rejects_a_directory_target(tmp_path: Path) -> None:
    workspace = _repo(tmp_path)
    (workspace / "pkg").mkdir()

    response = _call(
        _server(workspace=str(workspace)),
        "xenon_verify",
        {"claims": [{"kind": "file_changed", "target": "pkg"}]},
    )

    text = _text(response)
    assert response["result"]["isError"] is True
    assert "directory" in text
    # Answering `contradicted` here would accuse the caller of a lie for a
    # malformed claim; the tool has to say what it wants instead.
    assert "pkg" in text


def test_verify_without_a_base_says_the_comparison_was_incomplete(
    tmp_path: Path,
) -> None:
    workspace = _repo(tmp_path, dirty=("real.py",))

    payload = _verify(
        workspace,
        {
            "claims": [
                {"kind": "file_changed", "target": "real.py"},
                {"kind": "file_changed", "target": "already_committed.py"},
            ]
        },
    )

    assert payload["baseline_missing"] is True
    assert payload["how_to_fix"]
    # The verdict token is the pre-registered one; the sentence must not claim
    # the workspace was checked when only the uncommitted diff was.
    assert payload["verdict"] == "contradicted"
    assert "shows no such change" not in payload["answer"]
    assert "base" in payload["answer"]
    missing = next(
        item for item in payload["claims"] if item["path"] == "already_committed.py"
    )
    assert "不在未提交改动里" in missing["reason"]
    # A claim that *is* in the diff is still an unambiguous match.
    assert next(item for item in payload["claims"] if item["path"] == "real.py")[
        "verdict"
    ] == "matched"


def test_verify_with_a_base_keeps_the_complete_sentence(tmp_path: Path) -> None:
    workspace = _repo(tmp_path, dirty=("real.py",))

    payload = _verify(
        workspace, {"claims": [{"target": "real.py"}], "base": "HEAD"}
    )

    assert payload["baseline_missing"] is False
    assert payload["how_to_fix"] == ""
    assert payload["claims"][0]["verdict"] == "matched"


# ── a run that dies mid-flight must still hand back its record ──────────────


def test_run_task_reports_a_crashed_run_as_a_record_not_a_provider_string(
    tmp_path: Path, monkeypatch
) -> None:
    """The raw ``HTTPStatusError: 402 …`` was the whole answer an agent got.

    It named neither the task, nor the ledger (which exists), nor whether to
    retry — so the only thing a caller can do with it is guess.
    """

    import xenon.harness.llm as llm_mod
    import xenon.harness.runner as runner_mod
    import xenon.repl.system_config as config_mod
    import xenon.sandbox.backends as sandbox_mod

    class _Payment(Exception):
        # Shaped like httpx.HTTPStatusError: a status on a response object.
        response = types.SimpleNamespace(status_code=402)

    monkeypatch.setattr(
        llm_mod,
        "resolve_model_config",
        lambda *_a, **_k: types.SimpleNamespace(model_id="m"),
    )
    monkeypatch.setattr(llm_mod, "build_llm_loop_strategy", lambda *_a, **_k: object())

    def _boom(objective: str, **kwargs):
        raise _Payment("Client error '402 Payment Required' for url 'https://x/v1/messages'")

    monkeypatch.setattr(runner_mod, "run_task", _boom)
    monkeypatch.setattr(
        config_mod, "get_config", lambda: types.SimpleNamespace(sandbox=object())
    )
    monkeypatch.setattr(sandbox_mod, "spec_from_config", lambda _cfg: object())
    monkeypatch.setattr(sandbox_mod, "build_runtime", lambda *_a, **_k: None)

    server = _server(workspace=str(tmp_path), permission="read-only")
    response = _call(server, "xenon_run_task", {"objective": "do it"})

    assert response["result"]["isError"] is False
    payload = json.loads(_text(response))
    assert payload["phase"] == "failed"
    assert payload["accepted"] is False
    assert payload["error"]["kind"] == "llm"
    assert payload["error"]["retryable"] is False
    # The caller has to be able to find the record, and to name the run.
    assert payload["task_id"].startswith("mcp-")
    assert payload["ledger"].endswith(f"{payload['task_id']}.jsonl")
    assert "额度" in payload["next_step"]


def test_run_task_owns_the_task_id_it_reports(tmp_path: Path, monkeypatch) -> None:
    """A failing run is only findable if the id was chosen before it started."""

    import xenon.harness.llm as llm_mod
    import xenon.harness.runner as runner_mod
    import xenon.repl.system_config as config_mod
    import xenon.sandbox.backends as sandbox_mod

    seen: dict[str, object] = {}

    def _boom(objective: str, **kwargs):
        seen.update(kwargs)
        raise RuntimeError("died")

    monkeypatch.setattr(
        llm_mod,
        "resolve_model_config",
        lambda *_a, **_k: types.SimpleNamespace(model_id="m"),
    )
    monkeypatch.setattr(llm_mod, "build_llm_loop_strategy", lambda *_a, **_k: object())
    monkeypatch.setattr(runner_mod, "run_task", _boom)
    monkeypatch.setattr(
        config_mod, "get_config", lambda: types.SimpleNamespace(sandbox=object())
    )
    monkeypatch.setattr(sandbox_mod, "spec_from_config", lambda _cfg: object())
    monkeypatch.setattr(sandbox_mod, "build_runtime", lambda *_a, **_k: None)

    server = _server(workspace=str(tmp_path), permission="read-only")
    payload = json.loads(
        _text(_call(server, "xenon_run_task", {"objective": "do it"}))
    )

    assert seen["task_id"] == payload["task_id"]
    # …and that id is what the ledger path is built from, so the path we hand
    # back on failure names the file the runner would have written.
    assert payload["task_id"] in payload["ledger"]


# ── a blocked run explains itself in the same call ──────────────────────────


def _refused_ledger(path: Path) -> None:
    """A ledger shaped like a read-only refusal: veto, then blocked."""

    from xenon.ledger.events import EventKind, EventSource
    from xenon.ledger.store import Ledger

    ledger = Ledger(path, "t")
    ledger.append(EventKind.TASK_STARTED, EventSource.RUNTIME, {"objective": "write it"})
    ledger.append(
        EventKind.POLICY_DECISION,
        EventSource.GATE,
        {
            "kind": "veto",
            "reason": "read-only mode",
            "scope": ["edit", "probe.txt"],
        },
    )
    ledger.append(
        EventKind.STATE_TRANSITION,
        EventSource.RUNTIME,
        {"from": "running", "to": "blocked", "reason": "read-only mode"},
    )


def _stub_run(
    tmp_path: Path, monkeypatch, *, accepted: bool, phase: str, evidence: str,
    make_ledger=_refused_ledger,
):
    import xenon.harness.llm as llm_mod
    import xenon.harness.runner as runner_mod
    import xenon.repl.system_config as config_mod
    import xenon.sandbox.backends as sandbox_mod

    ledger = tmp_path / "task.jsonl"
    make_ledger(ledger)

    class _Run:
        ledger_path = ledger
        result = types.SimpleNamespace(
            task_id="t",
            phase=types.SimpleNamespace(value=phase),
            accepted=accepted,
            evidence_status=types.SimpleNamespace(value=evidence),
            answer="",
            stop_signal="",
            debt=(),
        )

    monkeypatch.setattr(
        llm_mod, "resolve_model_config", lambda *_a, **_k: types.SimpleNamespace(model_id="m")
    )
    monkeypatch.setattr(llm_mod, "build_llm_loop_strategy", lambda *_a, **_k: object())
    monkeypatch.setattr(runner_mod, "run_task", lambda objective, **kwargs: _Run())
    monkeypatch.setattr(
        config_mod, "get_config", lambda: types.SimpleNamespace(sandbox=object())
    )
    monkeypatch.setattr(sandbox_mod, "spec_from_config", lambda _cfg: object())
    monkeypatch.setattr(sandbox_mod, "build_runtime", lambda *_a, **_k: None)
    return _server(workspace=str(tmp_path), permission="read-only"), ledger


def test_a_blocked_run_says_why_and_what_to_do(tmp_path: Path, monkeypatch) -> None:
    """Observed live: `phase=blocked, answer="", debt=[], stop_signal=""`.

    Every field that could explain a failure was empty, while the ledger had
    the refusal in it all along.  A caller should not need a second round trip
    to learn "the server was read-only".
    """

    server, _ledger = _stub_run(
        tmp_path, monkeypatch, accepted=False, phase="blocked", evidence="abstained"
    )

    payload = json.loads(_text(_call(server, "xenon_run_task", {"objective": "write it"})))

    assert payload["accepted"] is False
    blocking = payload["blocking"]
    assert "read-only" in blocking["reason"]
    assert blocking["facts"], "the decisive fact has to travel with the answer"
    assert "--permission" in blocking["next_step"]


def test_a_delivered_run_carries_what_was_actually_verified(
    tmp_path: Path, monkeypatch
) -> None:
    """`evidence: verified` next to `claims: 0` needs the number to be visible."""

    server, ledger = _stub_run(
        tmp_path, monkeypatch, accepted=True, phase="finalized", evidence="verified"
    )
    from xenon.ledger.events import EventKind, EventSource
    from xenon.ledger.store import Ledger

    Ledger(ledger, "t").append(
        EventKind.DELIVERED,
        EventSource.RUNTIME,
        {"answer": "done", "claims": [], "verdicts": [], "finalize": {"verified_paths": []}},
    )

    payload = json.loads(_text(_call(server, "xenon_run_task", {"objective": "write it"})))

    assert payload["accepted"] is True
    assert payload["proof"] == {
        "claims": 0,
        "satisfied": 0,
        "verified_paths": [],
        "obligations": [],
    }
    assert "blocking" not in payload


def test_an_unreadable_ledger_does_not_turn_a_finished_task_into_a_failure(
    tmp_path: Path, monkeypatch
) -> None:
    """`_run_task` reads the diagnosis back best-effort; a bad read is not a crash."""

    server, ledger = _stub_run(
        tmp_path, monkeypatch, accepted=False, phase="blocked", evidence="abstained"
    )

    import xenon.replay as replay_mod

    def _boom(_events):
        raise RuntimeError("ledger is unreadable")

    monkeypatch.setattr(replay_mod, "why", _boom)

    payload = json.loads(
        _text(_call(server, "xenon_run_task", {"objective": "write it"}))
    )

    assert payload["phase"] == "blocked"
    assert payload["proof"] == {}
    assert "blocking" not in payload


def _blocked_ledger(path: Path, *, cause: str | None) -> None:
    """A refusal ledger, with or without the cause the kernel now writes."""

    from xenon.ledger.events import EventKind, EventSource
    from xenon.ledger.store import Ledger

    ledger = Ledger(path, "t")
    ledger.append(EventKind.TASK_STARTED, EventSource.RUNTIME, {"objective": "write it"})
    veto = {"kind": "veto", "reason": "read-only mode", "scope": ["edit"]}
    blocked = {"from": "running", "to": "blocked", "reason": "read-only mode"}
    if cause is not None:
        veto["cause"] = cause
        blocked["cause"] = cause
    ledger.append(EventKind.POLICY_DECISION, EventSource.GATE, veto)
    ledger.append(EventKind.STATE_TRANSITION, EventSource.RUNTIME, blocked)


def test_a_blocked_run_answers_with_a_code_and_a_sentence(
    tmp_path: Path, monkeypatch
) -> None:
    """A client that must act on a refusal needs a token, not only prose."""

    server, _ = _stub_run(
        tmp_path, monkeypatch, accepted=False, phase="blocked", evidence="abstained",
        make_ledger=lambda path: _blocked_ledger(path, cause="permission_denied"),
    )

    payload = json.loads(
        _text(_call(server, "xenon_run_task", {"objective": "write it"}))
    )

    assert payload["blocking"]["code"] == "permission_denied"
    assert "read-only mode" in payload["blocking"]["reason"]


def test_a_blocked_run_from_an_old_ledger_says_unknown_not_a_guess(
    tmp_path: Path, monkeypatch
) -> None:
    server, _ = _stub_run(
        tmp_path, monkeypatch, accepted=False, phase="blocked", evidence="abstained",
        make_ledger=lambda path: _blocked_ledger(path, cause=None),
    )

    payload = json.loads(
        _text(_call(server, "xenon_run_task", {"objective": "write it"}))
    )

    assert payload["blocking"]["code"] == "unknown"


# ── base=auto: the one start the server can honestly observe ────────────────


def _dated_commit(workspace: Path, message: str, when: str) -> None:
    """Commit with a fixed author/committer date, so "before" can be tested."""

    import os
    import subprocess

    env = {
        **os.environ,
        "GIT_AUTHOR_DATE": when,
        "GIT_COMMITTER_DATE": when,
    }
    run = ["git", "-c", "user.email=a@b", "-c", "user.name=t"]
    subprocess.run([*run, "add", "-A"], cwd=str(workspace), check=True, capture_output=True, env=env)
    subprocess.run(
        [*run, "commit", "-qm", message],
        cwd=str(workspace),
        check=True,
        capture_output=True,
        env=env,
    )


def test_auto_base_resolves_to_the_commit_before_the_server_started(
    tmp_path: Path,
) -> None:
    """The common failure: the caller does not know the session's first commit.

    `xenon_verify` without a base compares against uncommitted changes only and
    says so — but a client that has just committed its work has nothing left
    uncommitted, so it gets `contradicted` and no way forward.  `auto` answers
    from an instant the server itself witnessed.
    """

    import subprocess

    workspace = tmp_path / "ws"
    workspace.mkdir()
    subprocess.run(
        ["git", "init", "-q"], cwd=str(workspace), check=True, capture_output=True
    )
    (workspace / "base.py").write_text("x = 1", encoding="utf-8")
    _dated_commit(workspace, "baseline", "2020-01-01T00:00:00")
    (workspace / "committed.py").write_text("y = 2", encoding="utf-8")
    _dated_commit(workspace, "work", "2020-01-02T00:00:00")

    server = _server(workspace=str(workspace), allow_any_workspace=True)
    # The session began after the baseline and before "work".
    server._started_at = time.mktime(time.strptime("2020-01-01T12:00:00", "%Y-%m-%dT%H:%M:%S"))

    payload = json.loads(
        _text(
            _call(
                server,
                "xenon_verify",
                {"claims": [{"kind": "file_created", "target": "committed.py"}], "base": "auto"},
            )
        )
    )

    assert payload["base"], "auto must resolve to a real commit"
    assert payload["base_requested"] == "auto"
    assert "server started" in payload["base_source"]
    assert payload["claims"][0]["verdict"] == "matched"
    assert payload["baseline_missing"] is False


def test_auto_base_says_so_when_there_is_no_commit_yet(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "a.py").write_text("x", encoding="utf-8")

    server = _server(workspace=str(workspace), allow_any_workspace=True)
    payload = json.loads(
        _text(
            _call(
                server,
                "xenon_verify",
                {"claims": [{"kind": "file_changed", "target": "a.py"}], "base": "auto"},
            )
        )
    )

    assert payload["base"] == ""
    assert payload["baseline_missing"] is True
    assert "base=auto" in payload["how_to_fix"]


def test_an_explicit_base_is_echoed_as_asked_not_as_auto(tmp_path: Path) -> None:
    workspace = _repo(tmp_path, dirty=("a.py",))

    payload = _verify(workspace, {"claims": [{"kind": "file_changed", "target": "a.py"}]})

    assert payload["base_requested"] == ""
    assert payload["base_source"] == ""


# ── scope=session: the cross-turn question without N reports ────────────────


def _ledger_with(tmp_path: Path, name: str, *, delivered: bool) -> Path:
    from xenon.ledger.events import EventKind, EventSource
    from xenon.ledger.store import Ledger

    path = tmp_path / "ledgers" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    ledger = Ledger(path, path.stem)
    ledger.append(
        EventKind.TASK_STARTED, EventSource.RUNTIME, {"objective": "o"}
    )
    if delivered:
        ledger.append(EventKind.DELIVERED, EventSource.RUNTIME, {"answer": "done"})
        ledger.append(
            EventKind.FINALIZED,
            EventSource.RUNTIME,
            {"evidence_status": "verified", "commit": "abc"},
        )
    else:
        ledger.append(
            EventKind.POLICY_DECISION,
            EventSource.GATE,
            {"kind": "veto", "reason": "read-only mode", "scope": ["edit"],
             "cause": "permission_denied"},
        )
        ledger.append(
            EventKind.STATE_TRANSITION,
            EventSource.RUNTIME,
            {"from": "running", "to": "blocked", "reason": "read-only mode",
             "cause": "permission_denied"},
        )
    return path


def test_session_scope_answers_which_turns_did_not_deliver(tmp_path: Path) -> None:
    """A caller asking "which of these turns failed?" should not need N calls."""

    _ledger_with(tmp_path, "mcp-aaa.jsonl", delivered=True)
    _ledger_with(tmp_path, "mcp-bbb.jsonl", delivered=False)

    payload = json.loads(
        _text(
            _call(
                _server(workspace=str(tmp_path)),
                "xenon_evidence",
                {"scope": "session", "ledger_dir": str(tmp_path / "ledgers")},
            )
        )
    )

    assert payload["scope"]["kind"] == "session"
    assert payload["scope"]["ledgers"] == 2
    rows = {row["ledger"]: row for row in payload["turns"]}
    assert rows["mcp-aaa.jsonl"]["delivered"] is True
    assert rows["mcp-bbb.jsonl"]["delivered"] is False
    assert rows["mcp-bbb.jsonl"]["code"] == "permission_denied"
    # The flood this exists to prevent: one row carries no full report.
    assert "claims" not in rows["mcp-bbb.jsonl"]


def test_session_scope_defaults_to_the_servers_ledger_dir(tmp_path: Path) -> None:
    ledger_dir = tmp_path / "server-ledgers"
    ledger_dir.mkdir()
    _ledger_with(tmp_path, "mcp-ccc.jsonl", delivered=True)
    (ledger_dir / "mcp-ccc.jsonl").write_bytes(
        (tmp_path / "ledgers" / "mcp-ccc.jsonl").read_bytes()
    )

    payload = json.loads(
        _text(
            _call(
                _server(ledger_dir=str(ledger_dir)),
                "xenon_evidence",
                {"scope": "session"},
            )
        )
    )

    assert payload["scope"]["directory"] == str(ledger_dir)
    assert payload["turns"][0]["ledger"] == "mcp-ccc.jsonl"


def test_session_scope_limits_how_many_turns_are_read(tmp_path: Path) -> None:
    for index in range(5):
        _ledger_with(tmp_path, f"mcp-{index}.jsonl", delivered=True)

    payload = json.loads(
        _text(
            _call(
                _server(workspace=str(tmp_path)),
                "xenon_evidence",
                {"scope": "session", "ledger_dir": str(tmp_path / "ledgers"), "limit": 2},
            )
        )
    )

    assert payload["scope"]["ledgers"] == 2


def test_session_scope_says_which_directory_it_could_not_find(tmp_path: Path) -> None:
    response = _call(
        _server(workspace=str(tmp_path)),
        "xenon_evidence",
        {"scope": "session", "ledger_dir": str(tmp_path / "nope")},
    )

    assert response["result"]["isError"] is True
    assert "ledger dir not found" in response["result"]["content"][0]["text"]


def test_a_ledger_that_cannot_be_read_does_not_hide_the_others(
    tmp_path: Path, monkeypatch
) -> None:
    """One corrupt file must not blank the cross-turn answer.

    The store is tolerant of a truncated line (append-only logs are written
    mid-crash), so this has to make the read *raise* — otherwise the test would
    assert something the store already handles.
    """

    import xenon.ledger.store as store_mod

    _ledger_with(tmp_path, "mcp-good.jsonl", delivered=True)
    (tmp_path / "ledgers" / "mcp-bad.jsonl").write_text("{}\n", encoding="utf-8")

    real_read = store_mod.Ledger.read

    def _read(self):
        if self.path.name == "mcp-bad.jsonl":
            raise OSError("disk disappeared")
        return real_read(self)

    monkeypatch.setattr(store_mod.Ledger, "read", _read)

    payload = json.loads(
        _text(
            _call(
                _server(workspace=str(tmp_path)),
                "xenon_evidence",
                {"scope": "session", "ledger_dir": str(tmp_path / "ledgers")},
            )
        )
    )

    rows = {row["ledger"]: row for row in payload["turns"]}
    assert rows["mcp-good.jsonl"]["delivered"] is True
    assert rows["mcp-bad.jsonl"]["readable"] is False


def test_scope_rejects_anything_but_task_or_session(tmp_path: Path) -> None:
    response = _call(
        _server(), "xenon_evidence", {"scope": "everything", "ledger": "x.jsonl"}
    )

    assert response["result"]["isError"] is True
    assert "task" in response["result"]["content"][0]["text"]


def test_session_scope_rejects_a_limit_that_is_not_a_number(tmp_path: Path) -> None:
    _ledger_with(tmp_path, "mcp-x.jsonl", delivered=True)

    response = _call(
        _server(workspace=str(tmp_path)),
        "xenon_evidence",
        {
            "scope": "session",
            "ledger_dir": str(tmp_path / "ledgers"),
            "limit": "many",
        },
    )

    assert response["result"]["isError"] is True
    assert "limit must be an integer" in response["result"]["content"][0]["text"]


def test_an_empty_ledger_is_a_row_not_a_crash(tmp_path: Path) -> None:
    """A zero-byte ledger is what a crashed run leaves behind."""

    _ledger_with(tmp_path, "mcp-real.jsonl", delivered=True)
    (tmp_path / "ledgers" / "mcp-empty.jsonl").write_bytes(b"")

    payload = json.loads(
        _text(
            _call(
                _server(workspace=str(tmp_path)),
                "xenon_evidence",
                {"scope": "session", "ledger_dir": str(tmp_path / "ledgers")},
            )
        )
    )

    rows = {row["ledger"]: row for row in payload["turns"]}
    assert rows["mcp-empty.jsonl"] == {
        "ledger": "mcp-empty.jsonl",
        "readable": True,
        "events": 0,
    }
    assert rows["mcp-real.jsonl"]["delivered"] is True


def test_verify_says_when_the_base_is_head_so_the_diff_is_empty_by_construction(
    tmp_path: Path,
) -> None:
    """Measured defect: `base=HEAD` after a commit reads as a confident denial.

    The claim is about a file that is in HEAD. Nothing changed *since* HEAD, so
    the probe finds no change and the old sentence said "the workspace shows no
    such change" — which is false: the workspace (HEAD) contains it.
    """

    workspace = _repo(tmp_path)
    import subprocess

    subprocess.run(
        ["git", "-c", "user.email=a@b", "-c", "user.name=t", "add", "-A"],
        cwd=str(workspace), check=True, capture_output=True,
    )

    payload = _verify(
        workspace,
        {"claims": [{"target": "base.py"}], "base": "HEAD"},
    )

    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=str(workspace), capture_output=True, text=True
    ).stdout.strip()

    assert payload["base_equals_head"] is True
    assert payload["base_commit"] == head
    assert "shows no such change" not in payload["answer"]
    assert "uncommitted" in payload["answer"]
    assert "HEAD" in payload["how_to_fix"]
    assert any("base_equals_head" in note for note in payload["notes"])


def test_verify_with_an_older_base_is_not_flagged_as_vacuous(tmp_path: Path) -> None:
    workspace = _repo(tmp_path)
    import subprocess

    (workspace / "new.py").write_text("y = 2", encoding="utf-8")
    subprocess.run(
        ["git", "-c", "user.email=a@b", "-c", "user.name=t", "add", "-A"],
        cwd=str(workspace), check=True, capture_output=True,
    )
    subprocess.run(
        ["git", "-c", "user.email=a@b", "-c", "user.name=t", "commit", "-qm", "add new"],
        cwd=str(workspace), check=True, capture_output=True,
    )

    payload = _verify(
        workspace, {"claims": [{"target": "new.py"}], "base": "HEAD~1"}
    )

    assert payload["base_equals_head"] is False
    assert payload["claims"][0]["verdict"] == "matched"
    assert payload["how_to_fix"] == ""


def test_verify_says_so_when_the_base_cannot_be_resolved(tmp_path: Path) -> None:
    workspace = _repo(tmp_path)

    payload = _verify(
        workspace, {"claims": [{"target": "base.py"}], "base": "not-a-ref"}
    )

    assert payload["base_commit"] == ""
    assert "无法解析" in payload["base_note"]
    assert payload["verdict"] == "unverified"


def test_evidence_distinguishes_receipt_paths_from_failed_changes(
    tmp_path: Path,
) -> None:
    from xenon.ledger.events import EventKind, EventSource
    from xenon.ledger.store import Ledger

    path = tmp_path / "task.jsonl"
    ledger = Ledger(path, "t")
    for status, effects in [
        ("ok", [{"type": "fs_write", "paths": ["a", "b"], "changed": True}]),
        (
            "timeout",
            [
                {"type": "fs_delete", "path": "a", "changed": True},
                {"type": "fs_write", "paths": ["b"], "changed": False},
                {"type": "fs_write", "paths": "invalid"},
                {"type": "fs_write", "paths": [None]},
                {"type": "read", "path": "read-only.txt"},
            ],
        ),
    ]:
        ledger.append(
            EventKind.TOOL_RECEIPT,
            EventSource.RUNTIME,
            {"receipt": {"status": status, "effects": effects}},
        )
    server = _server(workspace=str(tmp_path))
    report = json.loads(_text(_call(server, "xenon_evidence", {"ledger": str(path)})))
    assert report["delivery"]["receipt_paths"] == ["a", "b"]
    (effect,) = report["delivery"]["failed_file_effects"]
    assert effect["status"] == "timeout" and effect["type"] == "fs_delete"
    assert effect["path"] == "a" and effect["sha256"] is None
    assert not report["delivery"]["verified_paths"]


def test_session_and_diagnosis_follow_the_latest_task_start(tmp_path):
    from xenon.ledger.events import EventKind, EventSource
    from xenon.ledger.store import Ledger

    path = _ledger_with(tmp_path, "again.jsonl", delivered=True)
    ledger = Ledger.open(path)
    ledger.append(EventKind.TASK_STARTED, EventSource.RUNTIME, {"objective": "next"})
    original = path.read_bytes()
    server = _server(workspace=str(tmp_path))
    args = {"ledger": str(path)}
    task = json.loads(_text(_call(server, "xenon_evidence", args)))
    why = json.loads(_text(_call(server, "xenon_blocking_reason", args)))
    session = json.loads(_text(_call(server, "xenon_evidence", {
        "scope": "session", "ledger_dir": str(path.parent),
    })))
    row, = session["turns"]
    assert task["status"]["delivered"] is why["delivered"] is row["delivered"] is False
    assert row["events"] == why["events"] == task["integrity"]["events"] == 4
    assert row["evidence"] == why["evidence_status"] == ""
    assert path.read_bytes() == original


@pytest.mark.parametrize("finalized", [False, True])
@pytest.mark.parametrize("delivery", [None, {"answer": "done"}, {"accepted": False}, {}])
def test_delivery_requires_a_nonempty_unrejected_record(tmp_path, delivery, finalized):
    from xenon.ledger.events import EventKind, EventSource
    from xenon.ledger.store import Ledger
    from xenon.observability import aggregate, collect
    from xenon.replay import metrics, why
    from xenon.report import build_report, main

    path = tmp_path / "task.jsonl"
    ledger = Ledger(path, "task")
    ledger.append(EventKind.TASK_STARTED, EventSource.RUNTIME, {"objective": "test"})
    if delivery is not None:
        ledger.append(EventKind.DELIVERED, EventSource.RUNTIME, delivery)
    if finalized:
        ledger.append(EventKind.FINALIZED, EventSource.RUNTIME, {"evidence_status": "verified"})
    original = path.read_bytes()
    server = _server(workspace=str(tmp_path))
    args = {"ledger": str(path)}
    report = build_report(path)
    task = json.loads(_text(_call(server, "xenon_evidence", args)))
    diagnosis = json.loads(_text(_call(server, "xenon_blocking_reason", args)))
    session = json.loads(_text(_call(server, "xenon_evidence", {
        "scope": "session", "ledger_dir": str(tmp_path),
    })))
    expected = delivery == {"answer": "done"}
    assert task["status"] == report["status"]
    assert task["status"]["delivered"] is expected
    assert diagnosis == why(ledger.read())
    assert diagnosis["delivered"] is expected
    assert bool(diagnosis["proof"]) is expected
    assert session["turns"][0]["delivered"] is expected
    assert aggregate(collect(tmp_path))["turns"]["delivered"] == int(expected)
    assert metrics(ledger.read())["accepted"] is finalized
    assert not task["status"]["answer_verified"]
    assert main([str(path), "--strict", "--json"]) == 1
    assert path.read_bytes() == original


def test_invalid_history_is_not_a_success_in_read_only_views(tmp_path, capsys):
    from types import SimpleNamespace

    from xenon.main import _cmd_replay
    from xenon.observability import aggregate, collect

    p = _ledger_with(tmp_path, "old.jsonl", delivered=True)
    _ledger_with(tmp_path, "good.jsonl", delivered=True)
    renamed = p.with_name("export.jsonl")
    p.rename(renamed)
    raw = renamed.read_bytes()
    server = _server(workspace=str(tmp_path))
    args = SimpleNamespace(why=True, json=True)
    for data in (raw, raw.replace(b'"done"', b'"different"'), raw + b'{"kind":',
                 raw + b'{bad}\n', raw + b'\n', raw):
        renamed.write_bytes(data)
        valid = data == raw
        response = _call(server, "xenon_evidence", {"scope": "session", "ledger_dir": str(p.parent)})
        rows = {r["ledger"]: r for r in json.loads(_text(response))["turns"]}
        assert rows["good.jsonl"]["evidence"] == "verified"
        row = rows[renamed.name]
        assert row["readable"] is valid
        if not valid:
            assert row["code"] == "invalid_ledger"
            assert "evidence" not in row and "delivered" not in row
        why = _call(server, "xenon_blocking_reason", {"ledger": str(renamed)})
        assert why["result"]["isError"] is not valid
        stats = aggregate(collect(p.parent))
        assert stats["turns"]["delivered"] == (2 if valid else 1)
        assert stats["window"]["unreadable"] == ([] if valid else [renamed.name])
        for command in ("metrics", "replay"):
            assert _cmd_replay(command, str(renamed), args) == (0 if valid else 2)
            if not valid:
                assert "verified" not in capsys.readouterr().out
            else:
                capsys.readouterr()
        assert renamed.read_bytes() == data
