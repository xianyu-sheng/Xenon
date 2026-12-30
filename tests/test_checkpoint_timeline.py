import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from xenon.main import _cmd_replay
from xenon.replay import _checkpoint_line

SESSION = Path(__file__).resolve().parents[1] / "docs/evidence/pi-checkpoints/session.jsonl"


@pytest.mark.parametrize("module", ["xenon.report", "xenon.replay"])
def test_offline_replay_does_not_load_mcp(module):
    code = """
import importlib
import sys

def loaded_mcp():
    return [m for m in sys.modules if m == "xenon.mcp" or m.startswith("xenon.mcp.")]

importlib.import_module(sys.argv[1])
assert not loaded_mcp(), loaded_mcp()
from xenon.ledger.store import read_events
from xenon.replay import _hit_detail, render_timeline, timeline

output = render_timeline(timeline(read_events(sys.argv[2])))
assert "delete multiply lines 1-1 (previous change #3)" in output
# The recorded session has no truncated hit list. Exercise the cap as well.
assert "(truncated at 32)" in _hit_detail({"action": "add"}, {"truncated": True}, "after")
assert not loaded_mcp(), loaded_mcp()
"""
    subprocess.run([sys.executable, "-c", code, module, SESSION], check=True)


def test_real_checkpoint_replay(tmp_path, capsys):
    path = SESSION
    assert _cmd_replay("replay", str(path), SimpleNamespace()) == 0
    output = capsys.readouterr().out
    assert "reported Editor" in output
    assert "delete multiply lines 1-1 (previous change #3)" in output
    assert "previous change #5" in output and "multiply present" in output
    broken = tmp_path / "broken.jsonl"
    broken.write_bytes(path.read_bytes().replace(b"Editor", b"Writer"))
    assert _cmd_replay("replay", str(broken), SimpleNamespace()) == 2


def test_interval_labels():
    payload = {
        "action": "before",
        "changes": [
            {
                "target": "f.ts",
                "file_change": "modified",
                "text_changes": [{"action": "add", "claim_index": 0}],
                "match_locations": [{"claim_index": 0, "after": [3]}],
            }
        ],
    }
    line = _checkpoint_line(payload, {})
    assert "unattributed" in line and "add text#0 hits before none -> after lines 3" in line
    payload.update(
        overlap=True,
        interval_operations=[{"reported_actor": "A"}, {"reported_actor": "B"}],
    )
    assert "overlap A + B" in _checkpoint_line(payload, {})


def test_net_count_separate_from_hit_positions():
    change = {
        "target": "f.txt",
        "file_change": "modified",
        "text_changes": [{"claim_index": 0, "action": "add", "count": 1}],
        "match_locations": [
            {"claim_index": 0, "before": [1], "after": [1, 3], "truncated": False}
        ],
    }
    payload = {"action": "after", "changes": [change], "interval_operations": []}
    line = _checkpoint_line(payload, {})
    assert "add text#0 net +1 hits before lines 1 -> after lines 1,3" in line
    change["match_locations"][0].update(after=list(range(1, 33)), truncated=True)
    change["text_changes"][0]["count"] = 35
    line = _checkpoint_line(payload, {})
    assert "net +35" in line and "(truncated at 32)" in line


def test_deletion_reports_before_positions():
    change = {
        "target": "f.txt",
        "file_change": "modified",
        "text_changes": [{"claim_index": 0, "action": "delete", "count": 1}],
        "match_locations": [
            {"claim_index": 0, "before": [1, 3], "after": [1], "truncated": False}
        ],
    }
    payload = {"action": "after", "changes": [change], "interval_operations": []}
    line = _checkpoint_line(payload, {})
    assert "delete text#0 net -1 hits before lines 1,3 -> after lines 1" in line
    assert "truncated" not in line


def test_exactly_32_hits_not_truncated_and_33_truncated():
    change = {
        "target": "f.txt",
        "file_change": "modified",
        "text_changes": [{"claim_index": 0, "action": "add", "count": 32}],
        "match_locations": [
            {"claim_index": 0, "before": [], "after": list(range(1, 33)), "truncated": False}
        ],
    }
    payload = {"action": "after", "changes": [change], "interval_operations": []}
    line = _checkpoint_line(payload, {})
    assert "net +32" in line and "truncated" not in line
    change["match_locations"][0]["truncated"] = True
    change["text_changes"][0]["count"] = 33
    line = _checkpoint_line(payload, {})
    assert "net +33" in line and "(truncated at 32)" in line


def test_count_without_positions_still_shows_net():
    change = {
        "target": "f.txt",
        "file_change": "modified",
        "text_changes": [{"claim_index": 0, "action": "add", "count": 2}],
    }
    payload = {"action": "after", "changes": [change], "interval_operations": []}
    line = _checkpoint_line(payload, {})
    assert "add text#0 net +2" in line and "hits" not in line


def test_legacy_records_keep_per_side_spans():
    legacy = {
        "target": "f.txt",
        "file_change": "modified",
        "text_changes": [
            {
                "claim_index": 0,
                "action": "delete",
                "before": [{"start": 2, "end": 4}],
            },
            {
                "claim_index": 1,
                "action": "add",
                "after": [{"start": 7, "end": 7}],
            },
        ],
    }
    payload = {"action": "after", "changes": [legacy], "interval_operations": []}
    line = _checkpoint_line(payload, {})
    assert "delete text#0 lines 2-4" in line
    assert "add text#1 lines 7-7" in line
    assert "net" not in line and "hits" not in line
