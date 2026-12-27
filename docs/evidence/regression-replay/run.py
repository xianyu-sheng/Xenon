"""Replay a single disposable regression ledger through three independent readers."""

import json
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from xenon.ledger import Ledger, LedgerError
from xenon.mcp.client import MCPClient
from xenon.regression import Regression

NODE = "test_fee.py::test_fee"


def require(condition, label):
    if not condition:
        raise RuntimeError(label)


def replay(path, expected_exit):
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "xenon",
            "replay",
            str(path),
            "--test-cases",
            "--node-id",
            NODE,
        ],
        text=True,
        capture_output=True,
        timeout=60,
    )
    require(
        result.returncode == expected_exit,
        f"unexpected replay exit {result.returncode}",
    )
    if expected_exit == 0:
        rows = json.loads(result.stdout)
        require(
            [(r["node_id"], r["outcome"]) for r in rows]
            == [(NODE, "failed"), (NODE, "passed")],
            "unexpected node history",
        )
        print("CLI: failed -> passed")
    else:
        print("CLI: exit 2")


def evidence(path, expected_valid):
    args = [
        "-m",
        "xenon",
        "mcp-serve",
        "--permission",
        "read-only",
        "--workspace",
        str(path.parent),
        "--ledger-dir",
        str(path.parent),
    ]
    with closing(MCPClient.from_command(sys.executable, args)) as client:
        response = client.call_tool("xenon_evidence", {"ledger": str(path)})
        require(not response.get("isError"), "MCP tool error")
        result = json.loads(response["content"][0]["text"])
        valid = result["integrity"]["valid"]
        require(valid is expected_valid, "unexpected MCP integrity")
        print(f"MCP: integrity.valid={valid}")


def exercise(root):
    path = root / "shipping.jsonl"
    trial = Regression(
        root / "pair",
        Ledger.open(path, task_id="shipping"),
        {
            "test_fee.py": b"from shipping import fee\nfrom xenon_expect import check\n"
            b"def test_fee(): check(fee(199))\n",
            "pytest.ini": b"[pytest]\n",
        },
        {"shipping.py": b"def fee(n): return 0\n"},
        {"shipping.py": b"def fee(n): return 8 if n < 200 else 0\n"},
        node=NODE,
        requirement="Orders below 200 pay 8",
        original=0,
        expected=8,
    )
    trial.run("baseline")
    trial.run("candidate")
    report = trial.report()
    require(report["verdict"] == "fixed_for_scenario", "unexpected verdict")
    require([run["actual"] for run in report["runs"]] == [0, 8], "unexpected fees")
    print("report: fixed_for_scenario (0 -> 8)")
    replay(path, 0)
    evidence(path, True)

    # Preserve all bytes after the first record, including the stored tip.
    first, separator, rest = path.read_bytes().partition(b"\n")
    event = json.loads(first)
    require(
        rest and event["payload"]["requirement"] == "Orders below 200 pay 8",
        "missing freeze",
    )
    event["payload"]["requirement"] = "Orders below 200 pay 9"
    path.write_bytes(json.dumps(event).encode() + separator + rest)
    try:
        trial.report()
    except LedgerError:
        print("report: LedgerError")
    else:
        raise RuntimeError("report accepted edited history")
    replay(path, 2)
    evidence(path, False)


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        exercise(Path(directory).resolve())
