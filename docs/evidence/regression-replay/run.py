"""Replay disposable shipping ledgers through three independent readers."""

import json
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from xenon.catalog.gateway import LegacyToolGateway
from xenon.catalog.specs import CORE_SPECS, LEGACY_SPECS
from xenon.kernel.contracts import ToolCall
from xenon.ledger import EventKind, EventSource, Ledger, LedgerError
from xenon.ledger.case_history import case_history
from xenon.ledger.events import receipt_event_payload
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


def integrity(path):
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
        return result["integrity"]["valid"]


def evidence(path, expected_valid):
    valid = integrity(path)
    require(valid is expected_valid, "unexpected MCP integrity")
    print(f"MCP: integrity.valid={valid}")


OLD = b"def fee(n): return 0\n"
FIX = b"def fee(n): return 8 if n < 200 else 0\n"
TEST = b"from shipping import fee\ndef test_fee(): assert fee(199) == 8\n"
ACCEPTANCE = (
    b"from shipping import fee\nfrom xenon_expect import check\n"
    b"def test_fee(): check(fee(199))\n"
)


def pair(root, path, candidate):
    root.mkdir(exist_ok=True)
    return Regression(
        root / "pair",
        Ledger.open(path, task_id="shipping"),
        {"test_fee.py": ACCEPTANCE, "pytest.ini": b"[pytest]\n"},
        {"shipping.py": OLD},
        {"shipping.py": candidate},
        node=NODE,
        requirement="Orders below 200 pay 8",
        original=0,
        expected=8,
    )


def self_test(folder, ledger):
    gateway = LegacyToolGateway(specs=CORE_SPECS + LEGACY_SPECS, workspace=folder)
    call = ToolCall(
        "run_tests",
        {
            "test_paths": [NODE],
            "test_framework": "pytest",
            "test_args": ["-p", "no:cacheprovider", "-q"],
        },
    )
    receipt = gateway.execute(
        call, SimpleNamespace(workspace=str(folder), task_id=ledger.task_id)
    )
    ledger.append(
        EventKind.TOOL_RECEIPT, EventSource.TOOL, receipt_event_payload(receipt)
    )


def compare(root):
    # Freeze both pairs before the first self-test. Only implementation bytes
    # cross into the pair; check them against the actual candidate below.
    trials = {
        label: pair(root / label, root / label / "pair.jsonl", code)
        for label, code in [("A", FIX), ("B", OLD)]
    }
    print(
        "case | changed | self node | frozen outcome(actual) | verdict | MCP self/pair"
    )
    for label, trial in trials.items():
        folder = root / label / "self"
        folder.mkdir()
        ledger = Ledger.open(folder.parent / "self.jsonl", task_id=label)
        initial = {"shipping.py": OLD, "test_fee.py": TEST, "pytest.ini": b"[pytest]\n"}
        for name, data in initial.items():
            (folder / name).write_bytes(data)
        self_test(folder, ledger)
        if label == "A":
            (folder / "shipping.py").write_bytes(FIX)
        else:
            (folder / "test_fee.py").write_bytes(TEST.replace(b"== 8", b">= 0"))
        self_test(folder, ledger)
        changed = [
            name
            for name, data in initial.items()
            if (folder / name).read_bytes() != data
        ]
        rows = case_history(ledger.verified_snapshot(), node_id=NODE)
        require(
            [(r["outcome"], r["exit_code"]) for r in rows]
            == [("failed", 1), ("passed", 0)],
            f"{label}: unexpected self history: {rows}",
        )
        history = " -> ".join(r["outcome"] for r in rows)
        require(
            (folder / "shipping.py").read_bytes()
            == (trial.root / "candidate/shipping.py").read_bytes(),
            "candidate differs from pair",
        )
        trial.run("baseline")
        trial.run("candidate")
        report = trial.report()
        frozen = " -> ".join(
            f"{r.get('outcome', 'missing')}({r['actual']})" for r in report["runs"]
        )
        print(
            f"{label} | {', '.join(changed)} | {NODE} {history} | {frozen} | "
            f"{report['verdict']} | {integrity(ledger.path)}/{integrity(trial.ledger.path)}"
        )


def exercise(root):
    path = root / "shipping.jsonl"
    trial = pair(root, path, FIX)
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
        if sys.argv[1:] == ["--compare"]:
            compare(Path(directory).resolve())
        elif not sys.argv[1:]:
            exercise(Path(directory).resolve())
        else:
            raise SystemExit("usage: run.py [--compare]")
