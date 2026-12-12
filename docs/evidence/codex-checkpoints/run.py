"""Exercise Xenon via Codex App Server using a scratch repository and Codex home."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import xenon.kernel  # noqa: F401
from xenon.ledger.events import Event


def demo(server: subprocess.Popen, repo: Path) -> list[dict]:
    def rpc(number, method, **params):
        msg = {"method": method, "params": params}
        if number:
            msg["id"] = number
        print(json.dumps(msg), file=server.stdin, flush=True)
        if not number:
            return
        for line in server.stdout:
            response = json.loads(line)
            if response.get("id") == number and "method" not in response:
                if "error" in response:
                    raise RuntimeError(response["error"])
                return response["result"]
        raise RuntimeError("Codex stopped or timed out")

    rpc(
        1,
        "initialize",
        clientInfo={"name": "xenon_demo", "version": "1.0"},
        capabilities={"experimentalApi": True},
    )
    rpc(None, "initialized")
    thread = rpc(
        2,
        "thread/start",
        ephemeral=True,
        cwd=str(repo),
        approvalPolicy="never",
        sandbox="read-only",
    )["thread"]["id"]
    status = rpc(3, "mcpServerStatus/list", threadId=thread, serverName="xenon")
    tools = status["data"][0]["tools"]
    if "operation" not in tools["xenon_verify"]["inputSchema"]["properties"]:
        raise RuntimeError("Old Xenon MCP. Restart with the current checkout.")
    print("Task: keep add, implement multiply and double in calc.py")
    print(
        f"Codex connected / {len(tools)} MCP tools / xenon_verify / scripted edits",
        flush=True,
    )
    path = repo / "calc.py"
    snippets = ["def add(", "def multiply(", "def double("]
    claims = [{"target": path.name, "expected_text": text} for text in snippets]
    args = {"claims": claims}
    previous = ""
    original = "def add(a, b): return a + b\n"
    multiply = "def multiply(a, b): return a * b\n"
    double = "def double(a): return 2 * a\n"
    edits = [
        (None, original),
        ("Writer", original + multiply),
        ("Writer", original + "\n" + multiply),
        ("Editor", original + double),
        ("Editor", original + "\n" + double),
        ("Writer", original + "\n" + double + multiply),
    ]
    events = []
    for step, (actor, body) in enumerate(edits):
        path.write_text(body, encoding="utf-8")
        args["checkpoint"] = (
            "start" if step == 0 else "finish" if step == 5 else "observe"
        )
        if actor:
            args["operation"] = {
                "reported_actor": actor,
                "tool": "write_text",
                "call_id": f"edit-{step}",
            }
        out = rpc(
            step + 4,
            "mcpServer/tool/call",
            server="xenon",
            threadId=thread,
            tool="xenon_verify",
            arguments=args,
        )
        if out.get("isError"):
            raise RuntimeError(out["content"][0]["text"])
        data = json.loads(out["content"][0]["text"])
        event = Event.from_dict(data["event"])
        if (
            not event.verify_hash()
            or event.prev_hash != previous
            or event.seq != step + 1
        ):
            raise RuntimeError("invalid checkpoint chain")
        previous = event.hash
        args["checkpoint_id"] = data["checkpoint_id"]
        events.append(event.to_dict())
        states = [row["present_now"] for row in data["findings"]]
        if states != [True, step in (1, 2, 5), step >= 3]:
            raise RuntimeError("wrong presence result")
        reported = event.payload["operation"]
        actions = [
            ("+" if item["action"] == "add" else "-")
            + snippets[item["claim_index"]][4:-1]
            for file in event.payload["changes"]
            for item in file["text_changes"]
        ]
        label = reported["reported_actor"] if reported else "baseline"
        summary = (
            " ".join(actions)
            if actions
            else ("add present" if not step else "formatting only in fixture")
        )
        print(f"{step}  {label:<9}  {summary:<30}  {event.hash[:10]}", flush=True)

    existing, restored, retained = data["findings"]
    if not (
        existing["present_at_start"]
        and not existing["newly_present"]
        and restored["present_at_sequences"] == [2, 3, 6]
        and retained["newly_present"]
        and len(data["timeline"]) == 5
        and not data["answer_verified"]
    ):
        raise RuntimeError("unexpected final report")
    print("Finish: add retained, multiply restored, double added.")
    print("6 linked samples. Literal text only. No tests or model turn.")
    return events


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--ledger",
        type=Path,
        help="Save the six hash-linked events to a new JSONL file",
    )
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="xenon-codex-") as folder:
        root = Path(folder).resolve()
        home, repo = root / "codex", root / "repo"
        home.mkdir()
        repo.mkdir()
        env = dict(os.environ, CODEX_HOME=str(home))
        subprocess.run(
            [
                "codex",
                "mcp",
                "add",
                "xenon",
                "--",
                sys.executable,
                "-m",
                "xenon",
                "mcp-serve",
                "--workspace",
                str(repo),
                "--permission",
                "read-only",
            ],
            env=env,
            cwd=repo,
            check=True,
            timeout=20,
            stdout=subprocess.DEVNULL,
        )
        with subprocess.Popen(
            ["codex", "app-server"],
            cwd=repo,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        ) as server:
            timer = threading.Timer(45, server.kill)
            timer.start()
            try:
                events = demo(server, repo)
            finally:
                timer.cancel()
                server.terminate()
    if args.ledger:
        with args.ledger.open("x", encoding="utf-8") as stream:
            for event in events:
                print(json.dumps(event, ensure_ascii=False), file=stream)


if __name__ == "__main__":
    main()
