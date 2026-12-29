"""Offline audit of report inputs. No notification is created or sent."""

import json
import os
import subprocess
import sys
import tempfile
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from runpy import run_path

from xenon.mcp.client import MCPClient
from xenon.report import build_report, render_comment


def observe(client, path, label):
    cache = path.with_suffix(".result.json")
    original = path.read_bytes(), cache.read_bytes()
    report = build_report(path)
    response = client.call_tool("xenon_evidence", {"ledger": str(path)})
    assert not response.get("isError")
    remote = json.loads(response["content"][0]["text"])
    cli = subprocess.run(
        [
            sys.executable,
            "-I",
            "-m",
            "xenon",
            "report",
            str(path),
            "--strict",
            "--json",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    local = json.loads(cli.stdout)
    for key in ("integrity", "gate", "status", "gaps", "verdicts", "task"):
        assert report[key] == remote[key] == local[key], (label, key)
    assert (path.read_bytes(), cache.read_bytes()) == original
    integrity, status = report["integrity"], report["status"]
    assert integrity["valid"]
    assert cli.returncode == 1 and status["answer_verified"] is False
    # This copy only tests the PR renderer. Never log the synthetic content.
    sample = deepcopy(report)
    sample["gaps"] = [{"id": "synthetic", "reason": "LOCAL_ONLY_REASON"}]
    sample["task"]["id"] = "LOCAL_ONLY_TASK"
    rendered = render_comment(sample)
    print(
        label,
        json.dumps(
            {
                "schema": report["schema_version"],
                "snapshot": integrity["snapshot"]["status"],
                "gate": report["gate"]["decision"],
                "answer_verified": status["answer_verified"],
                "strict_exit": cli.returncode,
                "intake": len(report["task"]["obligations"]),
                "verdicts": len(report["verdicts"]),
                "distinct_ids": len(
                    {row["obligation_id"] for row in report["verdicts"]}
                ),
                "gaps": len(report["gaps"]),
                "comment_mentions_ledger_file": path.name in render_comment(report),
                "sample_id_visible": "LOCAL_ONLY_TASK" in rendered,
                "sample_reason_visible": "LOCAL_ONLY_REASON" in rendered,
            },
            sort_keys=True,
        ),
    )
    return report


def audit(root, exercise, broken):
    exercise(root, broken)
    path = root / "ledger" / "finish.jsonl"
    args = [
        "-I",
        "-m",
        "xenon",
        "mcp-serve",
        "--permission",
        "read-only",
        "--workspace",
        str(root),
        "--ledger-dir",
        str(path.parent),
    ]
    with closing(MCPClient.from_command(sys.executable, args)) as client:
        first = observe(client, path, "subtraction" if broken else "addition")
        assert first["gate"]["decision"] == ("warn" if broken else "pass")
        if broken:
            return
        # Historical receipts cannot establish what is on disk after delivery.
        repo = root / "workspace"
        source = repo / "calc" / "add.py"
        saved = source.read_bytes()
        source.write_bytes(saved.replace(b"a + b", b"(a - b)"))
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "tests/test_add.py", "-q"],
            cwd=repo,
            capture_output=True,
            timeout=60,
            env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
        )
        assert result.returncode == 1, result.stdout
        later = observe(client, path, "workspace_changed")
        assert first == later
        print("independent_pytest", result.returncode, "same_report", first == later)
        source.write_bytes(saved)
        # Keep the ledger fixed and vary only the adjacent result cache.
        cache = path.with_suffix(".result.json")
        previous = cache.read_bytes()
        cached = json.loads(previous)
        cached["answer"] = "different cached answer"
        cache.write_text(json.dumps(cached), encoding="utf-8")
        conflict = observe(client, path, "cache_conflict")
        assert conflict["integrity"]["last_hash"] == first["integrity"]["last_hash"]
        assert conflict["integrity"]["snapshot"]["conflicts"] == ["answer"]
        assert conflict["gate"]["decision"] == "block"
        cache.write_bytes(previous)
        restored = observe(client, path, "restored")
        assert first == restored


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions must be enabled")
    run = run_path(str(Path(__file__).with_name("run.py")))["exercise"]
    for wrong in (False, True):
        with tempfile.TemporaryDirectory() as folder:
            audit(Path(folder), run, wrong)
