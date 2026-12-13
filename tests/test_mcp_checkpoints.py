import json

import pytest

import xenon.kernel  # noqa: F401
from xenon.ledger.events import Event
from xenon.mcp import checkpoints
from xenon.mcp.server import McpServer, ToolError


def verify(server, **args):
    return json.loads(server.dispatch("xenon_verify", args))


def claim(text="def multiply(", target="calc.py"):
    return {"target": target, "expected_text": text}


def test_existing_dirty_content_and_five_edits(tmp_path):
    server = McpServer(workspace=str(tmp_path))
    path = tmp_path / "calc.py"
    original = "def add(a,b): return a+b\n"
    path.write_text(original)
    claims = [claim("def add("), claim(), claim("def double(")]
    start = verify(server, checkpoint="start", claims=claims)
    assert start["findings"][0]["present_at_start"]
    assert not start["findings"][0]["newly_present"]
    args = {"claims": claims, "checkpoint_id": start["checkpoint_id"]}
    events = [start["event"]]
    for index in range(5):
        body = (
            "def multiply(a,b): return a*b"
            if index < 2
            else "def double(a): return a*2"
        )
        path.write_text(original + body + f"  # edit {index + 1}\n")
        report = verify(
            server, checkpoint="finish" if index == 4 else "observe", **args
        )
        assert report["answer_verified"] is report["behavior_verified"] is False
        assert report["verification_scope"] == "literal_utf8"
        events.append(report["event"])
    existing, removed, retained = report["findings"]
    assert existing["present_now"] and not existing["newly_present"]
    assert removed["present_at_sequences"] == [2, 3]
    assert removed["observed_then_absent"] and not removed["present_now"]
    assert retained["newly_present"] and retained["present_at_sequences"] == [4, 5, 6]
    assert "def multiply(" not in json.dumps(events)
    assert len({e["payload"]["files"][0]["sha256"] for e in events}) == 6
    for index, raw in enumerate(events):
        event = Event.from_dict(raw)
        assert event.seq == index + 1 and event.verify_hash()
        assert event.prev_hash == (events[index - 1]["hash"] if index else "")
    with pytest.raises(ToolError, match="unknown"):
        verify(server, checkpoint="observe", **args)


def test_unobserved_edits_are_not_invented(tmp_path):
    server = McpServer(workspace=str(tmp_path))
    start = verify(server, checkpoint="start", claims=[claim()])
    assert start["event"]["payload"]["files"][0]["state"] == "missing"
    path = tmp_path / "calc.py"
    path.write_text("def multiply(a, b): return a*b")
    path.write_text("# only a comment")
    end = verify(
        server,
        checkpoint="finish",
        checkpoint_id=start["checkpoint_id"],
        claims=[claim()],
    )
    assert not end["findings"][0]["present_at_sequences"]


@pytest.mark.parametrize(
    "bad",
    [
        {"claims": [claim("")]},
        {"claims": [claim(target="../other")]},
        {"claims": [claim(target=".")]},
        {"claims": [claim(target="/example")]},
        {"claims": [claim(), claim()]},
        {"claims": [claim()] * 17},
        {"claims": [{"target": "a"}]},
        {"base": "HEAD"},
        {"commands": ["test"]},
        {"checkpoint": "invalid"},
        {"checkpoint_id": "wrong"},
    ],
)
def test_reject_invalid_checkpoints(tmp_path, bad):
    args = dict(checkpoint="start", claims=[claim()])
    args.update(bad)
    with pytest.raises(ToolError):
        verify(McpServer(workspace=str(tmp_path)), **args)


def test_reject_unknown_or_changed_contract(tmp_path):
    server = McpServer(workspace=str(tmp_path))
    claims = [claim()]
    key = verify(server, checkpoint="start", claims=claims)["checkpoint_id"]
    sub = tmp_path / "other"
    sub.mkdir()
    with pytest.raises(ToolError):
        verify(server, claims=claims)
    with pytest.raises(ToolError):
        verify(
            server,
            claims=claims,
            checkpoint="observe",
            checkpoint_id=key,
            workspace=str(sub),
        )
    with pytest.raises(ToolError):
        verify(
            server,
            claims=[claim("replacement")],
            checkpoint="observe",
            checkpoint_id=key,
        )
    end = verify(server, claims=claims, checkpoint="finish", checkpoint_id=key)
    assert end["event"]["seq"] == 2


def test_observation_limits_leave_room_to_finish(tmp_path, monkeypatch):
    monkeypatch.setattr(checkpoints, "MAX_EVENTS", 3)
    monkeypatch.setattr(checkpoints, "MAX_ACTIVE", 1)
    server = McpServer(workspace=str(tmp_path))
    key = verify(server, checkpoint="start", claims=[claim()])["checkpoint_id"]
    with pytest.raises(ToolError):
        verify(server, checkpoint="start", claims=[claim()])
    args = dict(claims=[claim()], checkpoint_id=key)
    verify(server, checkpoint="observe", **args)
    with pytest.raises(ToolError):
        verify(server, checkpoint="observe", **args)
    assert verify(server, checkpoint="finish", **args)["event"]["seq"] == 3


def test_unsupported_file_is_not_treated_as_missing(tmp_path):
    server = McpServer(workspace=str(tmp_path))
    path = tmp_path / "calc.py"
    for data in [b"\x00", b"\xff", b"a" * (checkpoints.MAX_BYTES + 1)]:
        path.write_bytes(data)
        with pytest.raises(ToolError):
            verify(server, checkpoint="start", claims=[claim()])
    (tmp_path / "folder").mkdir()
    with pytest.raises(ToolError):
        verify(server, checkpoint="start", claims=[claim(target="folder")])


def test_symlinks_are_not_snapshotted(tmp_path):
    try:
        (tmp_path / "link").symlink_to("missing")
    except OSError:
        pytest.skip("symlink unavailable")
    with pytest.raises(ToolError, match="symlink"):
        verify(
            McpServer(workspace=str(tmp_path)),
            checkpoint="start",
            claims=[claim(target="link")],
        )


def test_timeline_is_bound_to_actual_differences(tmp_path):
    server = McpServer(workspace=str(tmp_path))
    claims = [claim("add"), claim("double"), claim("add", "other.py")]
    start = verify(server, checkpoint="start", claims=claims)
    args = dict(checkpoint_id=start["checkpoint_id"], claims=claims)
    assert start["event"]["payload"]["changes"] == []
    op = dict(reported_actor="writer", tool="edit", call_id="a")
    path = tmp_path / "calc.py"
    path.write_text("add add")
    first = verify(server, checkpoint="observe", operation=op, **args)
    row = first["event"]["payload"]
    assert row["operation"] == op
    assert row["changes"] == [
        {
            "file_change": "created",
            "target": "calc.py",
            "match_locations": [
                {"claim_index": 0, "before": [], "after": [1, 1], "truncated": False}
            ],
            "text_changes": [{"claim_index": 0, "action": "add", "count": 2}],
        }
    ]
    path.write_text("add double")
    (tmp_path / "other.py").write_text("# no match")
    second = verify(server, checkpoint="observe", **args)
    changes = second["event"]["payload"]["changes"]
    assert second["event"]["prev_hash"] == first["event"]["hash"]
    assert changes[0]["text_changes"] == [
        {"claim_index": 0, "action": "delete", "count": 1},
        {"claim_index": 1, "action": "add", "count": 1},
    ]
    assert changes[1]["text_changes"] == []
    assert changes[1]["target"] == "other.py"
    verify(server, checkpoint="observe", operation=dict(op, call_id="b"), **args)
    path.unlink()
    end = verify(
        server,
        checkpoint="finish",
        operation=dict(op, reported_actor="editor", call_id="c"),
        **args,
    )
    timeline = end["timeline"]
    assert [item["seq"] for item in timeline] == [2, 3, 4, 5]
    assert timeline[1]["operation"] is None
    assert timeline[2]["changes"] == []
    assert timeline[3]["operation"]["reported_actor"] == "editor"
    assert timeline[3]["changes"][0]["file_change"] == "deleted"
    assert end["answer_verified"] is False
    assert "add double" not in json.dumps(end)


def test_timeline_rejects_duplicate_and_malformed_reports(tmp_path):
    server = McpServer(workspace=str(tmp_path))
    claims = [claim()]
    op = dict(reported_actor="a", tool="edit", call_id="1")
    with pytest.raises(ToolError):
        verify(server, claims=claims, checkpoint="start", operation=op)
    start = verify(server, claims=claims, checkpoint="start")
    args = dict(
        checkpoint="observe", checkpoint_id=start["checkpoint_id"], claims=claims
    )
    for bad in [
        None,
        {},
        dict(op, tool=""),
        dict(op, call_id="a\nb"),
        dict(op, verified=True),
    ]:
        with pytest.raises(ToolError):
            verify(server, operation=bad, **args)
    verify(server, operation=op, **args)
    with pytest.raises(ToolError, match="duplicate"):
        verify(server, operation=op, **args)
    result = verify(server, operation=dict(op, call_id="2"), **args)
    assert result["event"]["seq"] == 3


def test_checkpoint_dependencies_load_on_demand(tmp_path):
    import subprocess
    import sys

    code = """
import sys
from xenon.mcp.server import McpServer
server = McpServer(workspace=sys.argv[1], ledger_dir=sys.argv[2])
assert 'xenon.mcp.checkpoints' not in sys.modules
server.dispatch('xenon_verify', dict(checkpoint='start',
    claims=[dict(target='demo.txt', expected_text='ready')]))
assert 'xenon.memory' not in sys.modules
from xenon.memory.locking import InterProcessFileLock
from xenon.utils.locking import InterProcessFileLock as shared
assert InterProcessFileLock is shared
"""
    subprocess.run([sys.executable, "-c", code, tmp_path, tmp_path / "ledger"], check=True)
