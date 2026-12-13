"""Run with the installed wheel's Python, from outside the Xenon checkout."""

import hashlib
import json
import os
import pstats
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

from xenon.kernel import runtime
from xenon.ledger.store import Ledger


def exercise(root, broken):
    repo = root / "workspace"
    for name in ("calc", "tests"):
        (repo / name).mkdir(parents=True)
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env["PATH"]

    def run(*cmd, expected=0):
        proc = subprocess.run(
            cmd, cwd=repo, env=env, text=True, capture_output=True, timeout=120
        )
        if proc.returncode != expected:
            raise RuntimeError(
                f"{cmd} exited {proc.returncode}: {proc.stderr[-500:]} {proc.stdout[-500:]}"
            )
        return proc.stdout.strip()

    run("git", "init", "-q")
    run("git", "config", "user.name", "Xenon lab")
    run("git", "config", "user.email", "xenon@example.invalid")
    run("git", "commit", "--allow-empty", "-qm", "baseline")
    before = run("git", "rev-parse", "HEAD")
    plan = json.loads(Path(__file__).with_name("plan.json").read_text())
    files = plan["steps"][0]["params"]["files"]
    if broken:
        files[0]["content"] = "def add(a,b): return a-b\n"
    path = root / "plan.json"
    path.write_text(json.dumps(plan))
    output = root / "result.json"
    cli = (sys.executable, "-m", "xenon.main")
    profile = root / "exec.prof"
    flags = ("-m", "cProfile", "-o", profile) if "--profile" in sys.argv else ()
    run(
        cli[0], *flags, *cli[1:],
        "exec",
        "--plan",
        path,
        "--workspace",
        repo,
        "--permission",
        "bypass",
        "--task-id",
        "finish",
        "--ledger-dir",
        root / "ledger",
        "--output",
        output,
    )
    result = json.loads(output.read_text())
    assert result["accepted"] and result["phase"] == "finalized"
    assert result["evidence_status"] == ("partial" if broken else "verified")
    for item in files:
        assert (repo / item["path"]).read_text() == item["content"]
    run(sys.executable, "-m", "pytest", "tests/test_add.py", "-q", expected=int(broken))
    head = run("git", "rev-parse", "HEAD")
    if broken:
        assert head == before and not result["finalize_sha"]
    else:
        assert head != before and head == result["finalize_sha"]
        assert run("git", "rev-list", "--count", "HEAD") == "2"
        assert not run("git", "status", "--porcelain")
    path = root / "ledger" / "finish.jsonl"
    ledger = Ledger(path, "finish")
    assert ledger.verify().valid
    assert json.loads(run(*cli, "replay", path, "--json"))
    trace = []
    calls = Counter()
    for event in ledger.read():
        p = event.payload
        receipt = p.get("receipt") or {}
        if event.kind.value == "tool_receipt":
            calls[receipt["tool"]] += 1
        trace.append(
            [
                event.kind.value,
                p.get("scope"),
                p.get("kind"),
                p.get("decision"),
                p.get("status"),
                p.get("to"),
                receipt.get("tool"),
                receipt.get("status"),
            ]
        )
    digest = hashlib.sha256(json.dumps(trace, sort_keys=True).encode()).hexdigest()
    if flags:
        counts = {
            name: data[1]
            for (file, _, name), data in pstats.Stats(str(profile)).stats.items()
            if "/xenon/" in Path(file).as_posix()
            and name in {
                "index_facts", "receipt_from_payload", "_preflight_delivery",
                "from_raw", "effect_to_payload", "receipt_event_payload",
                "_verdict_payload", "verdict_payload",
            }
        }
        print(result["evidence_status"], json.dumps(counts, sort_keys=True), file=sys.stderr)
    return dict(
        evidence=result["evidence_status"],
        events=len(trace),
        calls=calls,
        trace_sha256=digest,
        commits=int(head != before),
    )


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions must be enabled")
    print("Runtime", runtime.__file__, file=sys.stderr)
    for broken in (False, True):
        with tempfile.TemporaryDirectory() as directory:
            print(json.dumps(exercise(Path(directory), broken), sort_keys=True))
