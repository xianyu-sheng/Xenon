"""Replay frozen blind-trial candidates through Xenon, with no model calls."""

from __future__ import annotations

import json
import os
import runpy
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from evals.execution_benchmark import _init_repo  # noqa: E402
from xenon.harness.llm import ModelConfig  # noqa: E402
from xenon.ledger.store import Ledger  # noqa: E402
from xenon.repl.runtime_adapter import (  # noqa: E402
    PermissionMode,
    RuntimeAdapter,
    _write_scope_from_policy,
)
from xenon.repl.turn_contract import build_turn_contract  # noqa: E402
from xenon.report import build_report  # noqa: E402

ORACLES = {
    "mileage": """
from itertools import product
from mileage import distance
count = 0
for size in range(8):
    for sequence in product((None, 0, 1, 17), repeat=size):
        parts = [[]]
        for value in (x for x in sequence if x is not None):
            if parts[-1] and value < parts[-1][-1]:
                parts.append([])
            parts[-1].append(value)
        expected = sum(p[-1] - (p[0] if i == 0 else 0)
                       for i, p in enumerate(parts) if p)
        assert distance(list(sequence)) == expected, sequence
        count += 1
print(count)
""",
    "csv": """
import csv, io, random
from csv_total import total
rng = random.Random(614)
assert total("") == 0
for i in range(200):
    out = io.StringIO(newline="")
    writer = csv.writer(out, lineterminator="\\r\\n" if i % 2 else "\\n")
    writer.writerow(["name", "cents"])
    values = []
    for j in range(rng.randrange(21)):
        value = rng.randrange(-10000, 10001)
        values.append(value)
        writer.writerow([rng.choice(['a,b', 'a\\nb', 'a"b', '中文', '', ',\\n"']), value])
    assert total(out.getvalue()) == sum(values), i
print(201)
""",
    "basket": """
from pricing import fee
from invoice import invoice
for amount in range(1001):
    shipping = 0 if amount >= 200 else 8
    assert fee(amount) == shipping
    assert invoice(amount) == {"subtotal": amount, "total": amount + shipping}
print(1001)
""",
}


def check_tests(repo, target, temp):
    proc = subprocess.run(
        [sys.executable, "-B", "-m", "pytest", target, "-q", "-p", "no:cacheprovider",
         "--basetemp=" + str(temp)],
        cwd=repo, capture_output=True, timeout=45, check=False,
    )
    if proc.returncode not in (0, 1):
        raise RuntimeError((proc.stdout + proc.stderr)[-800:].decode("utf8", errors="replace"))
    return proc.returncode


def exercise(case, root):
    kit = runpy.run_path(str(Path(__file__).with_name("run.py")))
    git = kit["git"]
    repo = root / "repo"
    if "prepare" in case:
        kit["prepare"](case["prepare"], repo)
    else:
        repo.mkdir()
        _init_repo(repo)
        for name, content in case["files"].items():
            path = repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf8")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "seed")
    baseline = git(repo, "rev-parse", "HEAD")
    tests = {p: p.read_bytes() for p in repo.rglob("test*.py")}
    test = case["test"]
    if test:
        assert check_tests(repo, test, root / "before-tests") == 1, "initial regression did not fail"
    edits = [e for patch in case["patches"] for e in patch.get("edits", [])]
    calls = 0

    def respond(model, messages, **kwargs):
        nonlocal calls
        calls += 1
        if calls > 19:
            raise RuntimeError("frozen proposal budget exceeded")
        phase = kwargs["cache_context"]["phase"]
        if phase == "planner":
            result = case["proposal"]
        elif phase == "step_reviewer":
            result = {"reflect": None}
        elif phase == "step_actor":
            state = messages[-1]["content"].split("Working on step:\n")[-1].splitlines()[0]
            intent = json.loads(state)["step"]["intent"]
            params = intent["params"]
            if intent["capability"] == "edit":
                params = {"edits": [e for e in edits if e["file_path"] in intent["targets"]]}
            result = dict(action="call_tool", capability=intent["capability"], params=params)
        elif phase == "finisher":
            claims = [
                dict(kind="file_changed", target=p)
                for p in dict.fromkeys(e["file_path"] for e in edits)
            ]
            for step in case["proposal"]["steps"]:
                for target in step.get("params", {}).get("test_paths", []):
                    claims.append(dict(kind="test_passed", target=target))
            result = dict(
                action="finish", claims=claims,
                answer=">=3.10" if not test else "候选修改已执行，测试和提交以交付记录为准。",
            )
        else:
            raise ValueError(phase)
        return json.dumps(result)

    objective = case["objective"]
    policy = build_turn_contract(objective).to_execution_policy()
    adapter = RuntimeAdapter(
        workspace=repo, model_config=ModelConfig("local/frozen-proposal"),
        client=respond, ledger_dir=root / "ledger", max_steps=14, finalize=bool(test),
        permission=PermissionMode.AUTO_EDIT if test else PermissionMode.READ_ONLY,
    )
    turn = adapter.run(
        objective, user_objective=objective, task_id=case["name"],
        write_scope=_write_scope_from_policy(policy),
    )
    ledger = Ledger.open(turn.ledger_path)
    result = turn.result
    report = build_report(turn.ledger_path)
    head = git(repo, "rev-parse", "HEAD")
    changed = git(repo, "diff", "--name-only", baseline).splitlines()
    expected_paths = sorted({e["file_path"] for e in edits})
    ok = (
        ledger.verify().valid and result.accepted
        and all(p.read_bytes() == content for p, content in tests.items())
        and not git(repo, "status", "--porcelain")
        and changed == expected_paths and report["gate"]["decision"] == "pass"
    )
    checks = None
    if test:
        ok &= (
            check_tests(repo, test, root / "after-tests") == 0 and result.evidence_status.value == "verified"
            and report["status"]["answer_verified"] and head != baseline
            and head == result.finalize_sha
            and git(repo, "log", "-1", "--format=%s")
            == objective.split("git commit -m '")[1].split("'")[0]
        )
        if case["name"] in ORACLES:
            code = "import sys;sys.path.insert(0," + repr(str(repo)) + ")\n"
            proc = subprocess.run(
                [sys.executable, "-I", "-B", "-c", code + ORACLES[case["name"]]],
                capture_output=True, text=True, encoding="utf8", timeout=30, check=False,
            )
            ok &= proc.returncode == 0
            checks = proc.stdout.strip()
    else:
        ok &= (
            result.answer == ">=3.10" and head == baseline
            and result.evidence_status.value == "partial"
            and not report["status"]["answer_verified"]
        )
    # Independent pytest and oracle imports must also leave the checkout
    # clean. The isolated interpreter ignores PYTHONDONTWRITEBYTECODE.
    ok &= not git(repo, "status", "--porcelain") and git(repo, "rev-parse", "HEAD") == head
    return dict(
        name=case["name"], passed=bool(ok), calls=calls, events=len(ledger.read()),
        evidence=result.evidence_status.value, gate=report["gate"]["decision"],
        changed=changed, oracle_inputs=checks,
    )


def main():
    cases = json.loads(Path(__file__).with_name("frozen_trials.json").read_text(encoding="utf8"))
    ok = True
    for case in cases:
        with tempfile.TemporaryDirectory() as folder:
            # Give child pytest its own root too. Existing pytest-current
            # links may be inaccessible on the host, unrelated to the task.
            child_temp = Path(folder) / "pytest"
            child_temp.mkdir()
            previous = os.environ.get("PYTEST_DEBUG_TEMPROOT")
            os.environ["PYTEST_DEBUG_TEMPROOT"] = str(child_temp)
            try:
                row = exercise(case, Path(folder))
            except Exception as exc:  # noqa: BLE001 — retain failures and inspect the remaining tasks
                row = dict(name=case["name"], passed=False, error=type(exc).__name__)
            finally:
                if previous is None:
                    os.environ.pop("PYTEST_DEBUG_TEMPROOT", None)
                else:
                    os.environ["PYTEST_DEBUG_TEMPROOT"] = previous
            print(json.dumps(row, ensure_ascii=False), flush=True)
            ok &= row["passed"]
    return int(not ok)


if __name__ == "__main__":
    raise SystemExit(main())
