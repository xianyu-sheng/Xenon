"""Restart, overlapping writers, structural changes and history integrity."""

import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from xenon.mcp.server import McpServer, ToolError


@pytest.fixture
def task(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    directory = tmp_path / "evidence"
    claims = [{"target": "calc.py", "python_symbol": "Calculator.multiply"}]

    def call(
        action,
        key=None,
        *,
        actor=None,
        tool="edit",
        call_id="same",
        workspace=root,
        **kwargs,
    ):
        # New server on *every* request. No shared Python cache.
        server = McpServer(workspace=str(workspace), ledger_dir=str(directory))
        params = {"checkpoint": action, **kwargs}
        if key is not None:
            params["checkpoint_id"] = key
        if action != "replay":
            params.setdefault("claims", claims)
        if actor is not None:
            params["operation"] = {
                "reported_actor": actor,
                "tool": tool,
                "call_id": call_id,
            }
        return json.loads(server.dispatch("xenon_verify", params))

    return root / "calc.py", call


CODE = "class Calculator:\n    def multiply(self, x): return x * 2\n"


def test_replay_is_historical(task):
    path, call = task
    start = call("start")
    key = start["checkpoint_id"]
    assert start["durable"]
    call("before", key, actor="Writer")
    path.write_text(CODE)
    after = call("after", key, actor="Writer", outcome="ok")
    assert after["findings"][0]["newly_present"]
    assert (
        after["event"]["payload"]["changes"][0]["symbol_changes"][0]["action"] == "add"
    )
    finish = call("finish", key)
    path.write_bytes(b"\xff")
    replay = call("replay", key)
    assert replay == finish
    assert replay["finished"] and not replay["answer_verified"]
    assert replay["timeline"][1]["reported_outcome"] == "ok"
    with pytest.raises(ToolError, match="finished"):
        call("observe", key)


def test_overlapping_agents_keep_both_reports(task):
    path, call = task
    key = call("start")["checkpoint_id"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        seqs = list(
            pool.map(
                lambda name: call("before", key, actor=name)["event"]["seq"], ["A", "B"]
            )
        )
    assert sorted(seqs) == [2, 3]
    path.write_text(CODE)
    event = call("after", key, actor="B", outcome="failed")["event"]["payload"]
    assert event["reported_outcome"] == "failed" and event["changes"]
    assert event["overlap"] and {
        x["reported_actor"] for x in event["interval_operations"]
    } == {"A", "B"}
    assert call("replay", key)["pending"][0]["reported_actor"] == "A"
    with pytest.raises(ToolError, match="pending"):
        call("finish", key)
    call("after", key, actor="A")
    assert not call("finish", key)["pending"]


def test_change_before_call_not_assigned_to_incoming_actor(task):
    path, call = task
    key = call("start")["checkpoint_id"]
    path.write_text(CODE)
    event = call("before", key, actor="B")["event"]["payload"]
    assert event["changes"] and not event["interval_operations"]
    assert not call("after", key, actor="B")["event"]["payload"]["changes"]


def test_comments_strings_and_formatting_are_not_definitions(task):
    path, call = task
    path.write_text('# def multiply(\ns = "def multiply("\n')
    claims = [
        {"target": "calc.py", "expected_text": "def multiply("},
        {"target": "calc.py", "python_symbol": "Calculator.multiply"},
    ]
    start = call("start", claims=claims)
    assert start["verification_scope"] == "mixed"
    assert [row["present_now"] for row in start["findings"]] == [True, False]
    key = start["checkpoint_id"]
    path.write_text(CODE)
    call("observe", key, claims=claims)
    path.write_text("# shifted\n" + CODE)
    row = call("observe", key, claims=claims)["event"]["payload"]["changes"][0]
    assert "symbol_changes" not in row
    path.write_text(CODE.replace("* 2", "* 3"))
    change = call("observe", key, claims=claims)["event"]["payload"]["changes"][0][
        "symbol_changes"
    ][0]
    assert change["action"] == "modify"
    assert change["before"][0]["start"] == 3 and change["after"][0]["end"] == 2
    path.unlink()
    assert (
        call("finish", key, claims=claims)["event"]["payload"]["changes"][0][
            "symbol_changes"
        ][0]["action"]
        == "delete"
    )


def test_unparseable_intermediate_state_is_unknown(task):
    path, call = task
    path.write_text(CODE)
    key = call("start")["checkpoint_id"]
    path.write_text("class Calculator(")
    result = call("observe", key)
    assert result["findings"][0]["present_now"] is None
    assert not result["findings"][0]["observed_then_absent"]
    assert (
        result["event"]["payload"]["changes"][0]["symbol_changes"][0]["action"]
        == "unknown"
    )
    path.write_text(CODE)
    assert (
        call("finish", key)["event"]["payload"]["changes"][0]["symbol_changes"][0][
            "action"
        ]
        == "unknown"
    )


def test_wrong_workspace_target_or_tool_cannot_continue(task, tmp_path):
    _, call = task
    key = call("start")["checkpoint_id"]
    call("before", key, actor="A")
    with pytest.raises(ToolError, match="unknown"):
        call("replay", key, workspace=tmp_path)
    with pytest.raises(ToolError, match="same targets"):
        call(
            "observe",
            key,
            claims=[{"target": "calc.py", "expected_text": "Calculator.multiply"}],
        )
    with pytest.raises(ToolError, match="pending"):
        call("after", key, actor="A", tool="write")
    assert call("replay", key)["event"]["seq"] == 2


@pytest.mark.parametrize("broken", ["missing", "stale", "write_failed"])
def test_durable_checkpoint_requires_current_anchor(task, tmp_path, monkeypatch, broken):
    from xenon.ledger.store import Ledger

    _, call = task
    key = call("start")["checkpoint_id"]
    path = next(tmp_path.rglob(f"{key}.jsonl"))
    anchor = Ledger.open(path)._anchor_path()
    first = anchor.read_bytes()
    if broken == "write_failed":
        def fail(*args):
            raise OSError("cannot persist anchor")

        monkeypatch.setattr(Ledger, "_write_anchor", fail)
        with pytest.raises(ToolError, match="anchor"):
            call("observe", key)
    else:
        call("observe", key)
        if broken == "missing":
            anchor.unlink()
        else:
            anchor.write_bytes(first)
    saved = path.read_bytes()
    for action in ("observe", "replay"):
        with pytest.raises(ToolError, match="anchor"):
            call(action, key)
        assert path.read_bytes() == saved


@pytest.mark.parametrize("broken", ["rewrite", "truncate", "partial"])
def test_corrupt_history_cannot_continue(task, tmp_path, broken):
    _, call = task
    key = call("start")["checkpoint_id"]
    call("observe", key)
    ledger = next(tmp_path.rglob(f"{key}.jsonl"))
    data = ledger.read_bytes()
    changed = {
        "rewrite": data.replace(b"multiply", b"subtract"),
        "truncate": data.splitlines(keepends=True)[0],
        "partial": data + b'{"seq":3',
    }[broken]
    ledger.write_bytes(changed)
    for action in ("observe", "replay"):
        with pytest.raises(ToolError, match="invalid checkpoint ledger"):
            call(action, key)
    assert ledger.read_bytes() == changed


@pytest.mark.parametrize(
    "params",
    [
        {"target": "calc.py", "python_symbol": "bad()"},
        {"target": "calc.js", "python_symbol": "f"},
        {"target": "calc.py", "python_symbol": "f", "expected_text": "s"},
    ],
)
def test_invalid_symbol(task, params):
    _, call = task
    with pytest.raises(ToolError):
        call("start", claims=[params])


def test_invalid_action_arguments(task):
    _, call = task
    key = call("start")["checkpoint_id"]
    for action, kw in [
        ("before", {}),
        ("replay", {"actor": "writer"}),
        ("after", {"outcome": "wrong"}),
        ("observe", {"outcome": "ok"}),
    ]:
        with pytest.raises(ToolError):
            call(action, key, **kw)
    with pytest.raises(ToolError, match="unknown"):
        call("replay", "../wrong")


def test_literal_lf_does_not_match_crlf(task):
    path, call = task
    path.write_bytes(b"a\r\nb\r\n")
    claims = [{"target": "calc.py", "expected_text": "a\nb"}]
    result = call("start", claims=claims)
    assert result["findings"][0]["present_at_start"] is False


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_literal_line_diff_is_bounded(task, newline):
    path, call = task
    literal = "a" + newline + "b"
    claims = [{"target": "calc.py", "expected_text": literal}]
    block = (literal + newline).encode()
    path.write_bytes(block * 2)
    key = call("start", claims=claims)["checkpoint_id"]
    path.write_bytes(("# moved" + newline).encode() + block * 2)
    entry = call("observe", key, claims=claims)["event"]["payload"]["changes"][0]
    assert entry["text_changes"] == []
    assert entry["match_locations"] == [
        {"claim_index": 0, "before": [1, 3], "after": [2, 4], "truncated": False}
    ]
    path.write_bytes(block * 35)
    entry = call("finish", key, claims=claims)["event"]["payload"]["changes"][0]
    assert entry["match_locations"][0]["truncated"]
    assert len(entry["match_locations"][0]["after"]) == 32
    assert entry["text_changes"][0]["count"] == 33
