from pathlib import Path
from types import SimpleNamespace

from xenon.main import _cmd_replay
from xenon.replay import _checkpoint_line


def test_real_checkpoint_replay(tmp_path, capsys):
    path = (
        Path(__file__).resolve().parents[1]
        / "docs/evidence/pi-checkpoints/session.jsonl"
    )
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
    assert "unattributed" in line and "add text#0 lines 3" in line
    payload.update(
        overlap=True,
        interval_operations=[{"reported_actor": "A"}, {"reported_actor": "B"}],
    )
    assert "overlap A + B" in _checkpoint_line(payload, {})
