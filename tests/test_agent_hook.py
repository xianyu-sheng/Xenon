import json
import subprocess
import sys
from pathlib import Path

from xenon.ledger.store import Ledger
from xenon.replay import timeline


def test_two_command_hooks(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    path = tmp_path / "adapter.json"
    script = Path(__file__).resolve().parents[1] / "integrations/hooks/checkpoint.py"
    cfg = {
        "workspace": str(root),
        "ledgerDir": str(tmp_path / "records"),
        "claims": [{"target": "index.ts", "expected_text": "export const add"}],
    }

    def call(mode, **kwargs):
        path.write_text(json.dumps(cfg))
        return subprocess.run(
            [sys.executable, str(script), mode, str(path)],
            input=json.dumps(kwargs),
            capture_output=True,
            text=True,
            check=True,
        )

    cfg["checkpointId"] = call("start").stdout.strip()
    for actor, tool, post, body in [
        ("Codex", "apply_patch", "PostToolUse", "export const add = 1"),
        ("Claude", "Edit", "PostToolUseFailure", "// empty"),
    ]:
        cfg["actor"] = actor
        event = dict(
            tool_use_id="t1",
            tool_name=tool,
            cwd=str(root),
            tool_input={"content": "omit-me"},
        )
        assert not call("hook", hook_event_name="PreToolUse", **event).stderr
        (root / "index.ts").write_text(body)
        assert not call("hook", hook_event_name=post, **event).stderr
    assert "observation gap" in call("hook", hook_event_name=post, **event).stderr
    assert json.loads(call("finish").stdout)["finished"]
    file = next(tmp_path.rglob("*.jsonl"))
    assert "omit-me" not in file.read_text()
    rows = timeline(Ledger(file, cfg["checkpointId"]).read())
    assert "reported Codex" in rows[2]["line"]
    assert "failed" in rows[4]["line"] and "previous change #3" in rows[4]["line"]
