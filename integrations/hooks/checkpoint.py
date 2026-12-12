"""Optional Codex / Claude Code command hook. No tool arguments reach the ledger."""

import json
import sys
from pathlib import Path

from xenon.mcp.server import McpServer, ToolError


def run(config, mode, event=None):
    root = Path(config["workspace"])
    directory = Path(config["ledgerDir"])
    if not root.is_absolute() or not directory.is_absolute():
        raise ValueError("absolute workspace and ledgerDir required")
    args = {"claims": config["claims"], "checkpoint": mode}
    if mode != "start":
        args["checkpoint_id"] = config["checkpointId"]
    if mode == "hook":
        if Path(event["cwd"]).resolve() != root.resolve():
            return
        action = {
            "PreToolUse": "before",
            "PostToolUse": "after",
            "PostToolUseFailure": "after",
        }[event["hook_event_name"]]
        args.update(
            checkpoint=action,
            operation={
                "reported_actor": config["actor"],
                "tool": event["tool_name"],
                "call_id": event["tool_use_id"],
            },
        )
        if action == "after":
            args["outcome"] = (
                "failed"
                if event["hook_event_name"] == "PostToolUseFailure"
                else "unknown"
            )
    server = McpServer(workspace=str(root), ledger_dir=str(directory))
    return json.loads(server.dispatch("xenon_verify", args))


if __name__ == "__main__":
    mode, path = sys.argv[1:]
    try:
        config = json.loads(Path(path).read_text(encoding="utf-8"))
        data = run(config, mode, json.load(sys.stdin) if mode == "hook" else None)
        if mode != "hook":
            print(data["checkpoint_id"] if mode == "start" else json.dumps(data))
    except (ValueError, KeyError, TypeError, RuntimeError, ToolError, OSError) as error:
        if mode != "hook":
            raise
        print(f"Xenon observation gap: {error}", file=sys.stderr)
