"""Trace fixed proposals through the real delivery loop without a provider.

Run as python -m evals.execution_trace. Only disposable local repositories are
used. This measures execution and evidence handling, not model problem solving.
"""

from __future__ import annotations

import json
import re
import tempfile
from dataclasses import replace
from pathlib import Path

from evals import execution_benchmark as bench
from xenon.ledger.store import Ledger
from xenon.report import build_report

SOLUTIONS = {
    "calc": [
        "def add(a,b):\n    return a+b\n",
        "from calc import add\n\ndef test_add():\n    assert add(2,3)==5\n    assert add(-1,1)==0\n",
    ],
    "fix_bug": ["def add(a, b):\n    return a + b\n"],
    "cli_summary": [
        "def coverage_summary(stats):\n    return f\"Coverage: {stats['rules_total']} rules ran, {stats['rules_full']} declared full coverage\"\n"
    ],
    "json_report": [
        "def build_report(stats):\n    return {'stats': dict(stats), 'rules_total': stats['rules_total'], 'rules_full': stats['rules_full']}\n"
    ],
    "multi_file": ["def add(a, b):\n    return a + b\n"],
    "rename_function": ["def add(a, b):\n    return a + b\n\nsum_two = add\n"],
    "two_bugs": ["def add(a,b):\n    return a+b\n\ndef mul(a,b):\n    return a*b\n"],
    "format_price": ["def format_price(cents):\n    return f'${cents / 100:.2f}'\n"],
    "safe_div": ["def safe_div(a,b):\n    return a/b if b else None\n"],
    "config_default": ["def enabled(cfg):\n    return cfg.get('enabled', False)\n"],
}


def plan(case: bench.Case) -> dict:
    names = re.search(r"git add (.*?) && git commit", case.objective)[1].split()
    steps = []

    def add(kind, capability, params, expects):
        n = len(steps) + 1
        steps.append(
            dict(
                id=n,
                kind=kind,
                capability=capability,
                params=params,
                expects=expects,
                depends_on=[n - 1] if n > 1 else [],
            )
        )

    if case.name != "calc":
        add("inspect", "read", dict(file_path=names[0]), [])
    files = [
        dict(path=p, content=c)
        for p, c in zip(names, SOLUTIONS[case.name], strict=True)
    ]
    add(
        "edit",
        "edit",
        dict(files=files),
        [
            dict(id="f" + str(i), kind="file_changed", target=p)
            for i, p in enumerate(names)
        ],
    )
    add(
        "verify",
        "verify",
        dict(test_paths=[case.verify_cmd[3]], test_framework="pytest"),
        [dict(id="t", kind="test_passed", target=case.verify_cmd[3])],
    )
    return dict(analysis="read, implement and test", steps=steps)


def exercise(case, root, *, omitted=None, retry=False):
    proposal = plan(case)
    phases = []

    def respond(model, messages, **kwargs):
        phase = kwargs["cache_context"]["phase"]
        phases.append(phase)
        if phase == "planner":
            data = proposal
            if retry and phases.count("planner") == 1:
                data = plan(case)
                data["steps"][-2]["params"]["files"][0]["content"] = (
                    "def add(a, b):\n    return a * b\n"
                )
        elif phase == "step_actor":
            # Follow the active step. The runtime may dispatch reads and tests itself.
            prompt = messages[-1]["content"]
            state = prompt.split("Working on step:\n")[-1].splitlines()[0]
            intent = json.loads(state)["step"]["intent"]
            data = dict(
                action="call_tool",
                capability=intent["capability"],
                params=intent["params"],
            )
        elif phase == "step_reviewer":
            data = {"reflect": None}
        elif phase == "finisher":
            data = dict(
                action="finish",
                answer="实现已修改并完成测试。",
                claims=[c for step in proposal["steps"] for c in step["expects"]],
            )
        else:
            raise ValueError(f"Unexpected phase {phase}")
        return json.dumps(data)

    outcome = bench._run_case(
        case, root, bench.ModelConfig("local/scripted"), client=respond
    )
    if "ledger" not in outcome.task_state:
        return dict(
            case=case.name,
            omitted=omitted,
            phases=phases,
            expected_result=False,
            error=outcome.reason,
        )
    path = Path(outcome.task_state["ledger"])
    ledger = Ledger.open(path)
    events = ledger.read()
    report = build_report(path)
    verified = report["status"]["answer_verified"]
    clean = report["gate"]["decision"] == "pass"
    if omitted:
        # The independent test still passes. It cannot settle a missing edit.
        repo = Path(outcome.task_state["workspace"])
        # Both negative controls start with the benchmark and seed commits.
        expected = (
            bench._git(repo, "rev-list", "--count", "HEAD").stdout.strip() == "2"
            and not outcome.ok
            and not outcome.commit
            and outcome.test_returncode == 0
            and outcome.task_state["evidence"] != "verified"
            and not verified
            and any(
                e.kind.value == "debt_opened"
                and e.payload.get("target") == omitted
                and e.payload.get("kind") == "file_changed"
                for e in events
            )
        )
    else:
        expected = outcome.ok and clean and verified
    if retry:
        expected = (
            expected and phases.count("planner") == 2
            and any(c.get("recovered") and c["status"] == "unresolved" for c in report["claims"])
            and any(e.payload.get("receipt", {}).get("status") == "failed" for e in events)
        )
    return dict(
        case=case.name,
        omitted=omitted,
        retry=retry,
        expected_result=expected and ledger.verify().valid,
        phases=phases,
        external_check=outcome.ok,
        pytest=outcome.test_returncode,
        committed=bool(outcome.commit),
        evidence=outcome.task_state["evidence"],
        gate=report["gate"]["decision"],
        answer_verified=verified,
        gaps=[
            (e.seq, e.payload.get("kind"), e.payload.get("target"))
            for e in events
            if e.kind.value == "debt_opened"
        ],
        trace=[
            (
                e.seq,
                e.kind.value,
                e.payload.get("receipt", {}).get("tool"),
                e.payload.get("receipt", {}).get("status")
                or e.payload.get("status")
                or e.payload.get("decision")
                or e.payload.get("to"),
            )
            for e in events
        ],
    )


def delivery_cases():
    """Shared inputs for the CLI and the offline end-to-end CI job."""
    cases = [(case, None) for case in bench.CASES.values()]
    original = bench.CASES["rename_function"]
    for missing in ("test_utils.py", "other.py"):
        objective = (
            f"更新 utils.py 和 {missing}，运行 pytest test_utils.py。"
            + original.objective
        )
        cases.append((replace(original, objective=objective), missing))
    return cases


def main():
    ok = True
    for case, missing in delivery_cases():
        with tempfile.TemporaryDirectory() as root:
            result = exercise(case, Path(root), omitted=missing)
            print(json.dumps(result), flush=True)
            ok &= result["expected_result"]
    with tempfile.TemporaryDirectory() as root:
        result = exercise(bench.CASES["fix_bug"], Path(root), retry=True)
        print(json.dumps(result), flush=True)
        ok &= result["expected_result"]
    return int(not ok)


if __name__ == "__main__":
    raise SystemExit(main())
