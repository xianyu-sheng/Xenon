"""Exercise Xenon via Codex App Server using a scratch repository and Codex home."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import xenon.kernel  # noqa: F401
from xenon.ledger.events import Event


def demo(server: subprocess.Popen, repo: Path) -> None:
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
    if "xenon_verify" not in tools:
        raise RuntimeError("xenon_verify missing")
    print(f"Codex connected  /  {len(tools)} MCP tools  /  xenon_verify", flush=True)

    path = repo / "calc.py"
    snippets = ["def add(", "def multiply(", "def double("]
    claims = [{"target": path.name, "expected_text": text} for text in snippets]
    args = {"claims": claims}
    previous = ""
    original = "def add(a, b): return a + b\n"
    print("\ncalc.py        add       multiply   double    hash chain")
    for step in range(6):
        body = (
            ""
            if step == 0
            else (
                "def multiply(a, b): return a * b"
                if step < 3
                else "def double(a): return 2 * a"
            )
        )
        path.write_text(original + body + f"  # revision {step}\n", encoding="utf-8")
        args["checkpoint"] = (
            "start" if step == 0 else "finish" if step == 5 else "observe"
        )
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
        states = [row["present_now"] for row in data["findings"]]
        if states != [True, step in (1, 2), step >= 3]:
            raise RuntimeError("wrong presence result")
        label = "baseline" if not step else f"edit {step}"
        cells = "".join(f"{'yes' if state else '-':<10}" for state in states)
        print(f"{label:<15}{cells} {previous[:10]}", flush=True)

    existing, removed, retained = data["findings"]
    if not (
        existing["present_at_start"]
        and not existing["newly_present"]
        and removed["observed_then_absent"]
        and retained["newly_present"]
        and not data["answer_verified"]
    ):
        raise RuntimeError("unexpected final report")
    print("\nadd           present before editing")
    print("multiply      seen at edits 1 and 2, absent at finish")
    print("double        newly present at finish")
    print("\n6 linked observations  /  literal text only  /  no model turn")


def main():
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
                demo(server, repo)
            finally:
                timer.cancel()
                server.terminate()


if __name__ == "__main__":
    main()
