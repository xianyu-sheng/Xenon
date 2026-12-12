"""Drive Pi's hook interface with Node and real, independently restarted MCP processes."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from xenon.mcp.server import McpServer

EXTENSION = (
    Path(__file__).resolve().parents[1] / "integrations/pi/xenon-checkpoints/index.mjs"
)


def test_pi_automatically_captures_and_resumes(tmp_path):
    node = shutil.which("node")
    xenon = shutil.which("xenon")
    if not node or not xenon:
        pytest.skip("requires Node and the installed xenon CLI")
    repo = tmp_path / "src"
    repo.mkdir()
    directory = tmp_path / "ledgers"
    config = tmp_path / "pi.json"
    config.write_text(
        json.dumps(
            {
                "workspace": str(repo),
                "ledgerDir": str(directory),
                "actor": "Writer",
                "claims": [{"target": "calc.py", "python_symbol": "multiply"}],
            }
        ),
        encoding="utf8",
    )
    env = dict(
        os.environ, XENON_CHECKPOINT_CONFIG=str(config), XENON_BIN=xenon, XENON_ACTOR=""
    )
    script = """
        import {writeFileSync} from "node:fs"
        const {default: install} = await import(process.argv[1]);
        const ctx={cwd:process.cwd(),hasUI:false,sessionManager:{getSessionId:()=>"team"}};
        for (const [id, content] of [["a","def multiply(): pass"], ["b","# def multiply(): pass"]]) {
          const hooks = {};
          install({on:(name,callback)=>hooks[name]=callback});
          await hooks.session_start({},ctx);
          const event={toolName:"write",toolCallId:id,input:{content}};
          await hooks.tool_call(event,ctx);
          writeFileSync("calc.py",content);
          await hooks.tool_result({...event,isError:id==="b"},ctx);
          await hooks.session_shutdown();
        }
    """
    done = subprocess.run(
        [node, "--input-type=module", "-e", script, EXTENSION.as_uri()],
        cwd=repo,
        env=env,
        timeout=50,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "observation gap" not in done.stderr
    (pointer,) = (directory / "pi-sessions").iterdir()
    server = McpServer(workspace=str(repo), ledger_dir=str(directory))
    report = json.loads(
        server.dispatch(
            "xenon_verify",
            {"checkpoint": "replay", "checkpoint_id": pointer.read_text()},
        )
    )
    assert not report["pending"]
    assert report["event"]["seq"] == 5
    results = [e for e in report["timeline"] if e["action"] == "after"]
    assert [e["reported_outcome"] for e in results] == ["ok", "failed"]
    assert [e["changes"][0]["symbol_changes"][0]["action"] for e in results] == [
        "add",
        "delete",
    ]
    assert "def multiply()" not in json.dumps(report)
