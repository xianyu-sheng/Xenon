"""Reproduce the fixed tasks against a selected Xenon checkout. Offline by default."""

import argparse
import ast
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import zipfile
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
BASE = "5c242f5834e974c3e4e9d5dbad9f676d840dd1df"
hist = {
    "report": (
        "19e51c3",
        "xenon/report.py",
        "test_delivery_report",
        "test_gate_verdict_unverified_answer_summary",
        "import pytest\n",
        "gate_verdict 通过门禁但回答未验证时误称没有可核验声明，按回归测试澄清文案，不改变门禁规则",
    ),
    "sentence": (
        "6d92ad8",
        "xenon/repl/execution_policy.py",
        "test_execution_policy",
        "test_scoped_no_write_keeps_unrelated_writes",
        "from xenon.repl.execution_policy import extract_execution_signals\n",
        "英文禁止写入的作用域跨过句末句点，把下一句的 other 错当成了限制。让 _CLAUSE_BREAK 识别句末句点，文件名内部的点保留",
    ),
    "trace": (
        "2a7df99",
        "xenon/trace.py",
        "test_trace_tee",
        "test_the_json_report_carries_the_truncation_fields",
        "import json, xenon.kernel\nfrom pathlib import Path\nfrom xenon.trace import TraceRecorder, closure\n",
        "ClosureReport.to_dict 的 JSON 输出遗漏 truncated_calls 和 possibly_in_truncated_args。补全这两个字段，路径列表请和其他路径字段保持一致",
    ),
}
ro = {
    "github": "https://github.com/xianyu-sheng 看一下这个人的GitHub个人主页，并给我一份简洁报告",
    "read": "读取 pyproject.toml，只回答 project.requires-python 的值。",
    "find": "Find the file defining class GitFinalizer and reply with only its relative path.",
    "missing": "只读检查 pyproject.toml 中 project.scripts 下的 xenon-missing 入口，不存在请只回答“不存在”，不要修改文件。",
}
FIXTURES = ("fix_bug", "safe_div", "format_price", "multi_file")
EXPECTED = {"read": ">=3.10", "find": "xenon/catalog/finalizer.py", "missing": "不存在"}


def source(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def git(repo, *args):
    return subprocess.check_output(
        ["git", *args], cwd=repo, encoding="utf8", stderr=subprocess.PIPE
    ).strip()


def prepare(name, repo):
    from evals.execution_benchmark import CASES, _init_repo

    repo.mkdir()
    _init_repo(repo)
    if name in hist:
        ref, path, module, function, imports, bug = hist[name]
        archive = source("archive", "--format=zip", ref + "^", "xenon")
        with zipfile.ZipFile(io.BytesIO(archive)) as files:
            files.extractall(repo)
        tests = source("show", f"{ref}:tests/{module}.py").decode()
        node = next(
            n for n in ast.parse(tests).body if getattr(n, "name", "") == function
        )
        start = min([n.lineno for n in node.decorator_list] + [node.lineno])
        body = "\n".join(tests.splitlines()[start - 1 : node.end_lineno])
        test = "test_regression.py"
        (repo / test).write_text(imports + "\n" + body + "\n", encoding="utf8")
        objective = (
            f"请修复 {path}。{bug}。运行 python -m pytest {test} -q；"
            f"然后 git add {path} && git commit -m 'fix: {name}'；"
            "不要改测试来绕过，不要 push，不要创建 PR。"
        )
    elif name in ro:
        objective, test = ro[name], None
        for path in (
            "pyproject.toml",
            "xenon/catalog/finalizer.py",
            "xenon/catalog/worktree.py",
            "xenon/harness/runner.py",
        ):
            (repo / path).parent.mkdir(exist_ok=True, parents=True)
            (repo / path).write_bytes(source("show", BASE + ":" + path))
    else:
        case = CASES[name]
        case.setup(repo)
        objective, test = case.objective, case.verify_cmd[3]
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "seed")
    return objective, test


def check(repo, test):
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", test, "-q"],
        cwd=repo,
        capture_output=True,
        timeout=45,
    )
    if proc.returncode not in (0, 1) or (
        proc.returncode and b"failed" not in proc.stdout
    ):
        raise RuntimeError((proc.stdout + proc.stderr)[-500:])
    return proc.returncode


def repeated_lookups(events):
    seen = set()
    repeats = 0
    for event in events:
        data = event.payload
        if event.kind.value == "tool_started" and data["tool"] in ("read", "search"):
            key = data["tool"], json.dumps(data["params"], sort_keys=True)
            repeats += key in seen
            seen.add(key)
        if (
            event.kind.value == "tool_receipt"
            and data["receipt"]["tool"] == "apply_patch"
        ):
            seen.clear()
    return repeats


class ProfileRead:
    def request(self, view, action, decision):
        return (
            action.intent.capability.value == "remote"
            and action.intent.params.get("url")
            == "https://api.github.com/users/xianyu-sheng"
        )


def run(name, repo, objective, test):
    from evals.kernel_runner import ledger_usage
    from xenon.harness.llm import resolve_model_config
    from xenon.ledger.store import Ledger
    from xenon.repl.runtime_adapter import (
        PermissionMode,
        RuntimeAdapter,
        _write_scope_from_policy,
    )
    from xenon.repl.turn_contract import build_turn_contract
    from xenon.report import build_report

    base = git(repo, "rev-parse", "HEAD")
    policy = build_turn_contract(objective).to_execution_policy()
    config = replace(resolve_model_config(), temperature=0, max_tokens=1536)
    adapter = RuntimeAdapter(
        workspace=repo,
        model_config=config,
        ledger_dir=repo.parent / "ledger",
        permission=PermissionMode.READ_ONLY if not test else PermissionMode.AUTO_EDIT,
        max_steps=14,
        finalize=bool(test),
        allow_public_prompt=name == "github",
        approval=ProfileRead() if name == "github" else None,
    )
    start = time.monotonic()
    row = dict(name=name, model=config.model_id, passed=False)
    try:
        turn = adapter.run(
            objective,
            user_objective=objective,
            task_id=name,
            write_scope=_write_scope_from_policy(policy),
        )
    except Exception as exc:
        # Older versions can raise on a truncated plan. Keep the failed row.
        row.update(error=type(exc).__name__)
        return row
    finally:
        row.update(seconds=round(time.monotonic() - start, 1))
    result = turn.result
    ledger = Ledger.open(turn.ledger_path)
    events = ledger.read()
    receipts = [e.payload["receipt"] for e in events if e.kind.value == "tool_receipt"]
    changed = git(repo, "diff", "--name-only", base).splitlines()
    head = git(repo, "rev-parse", "HEAD")
    clean = not git(repo, "status", "--porcelain")
    valid = ledger.verify().valid
    row.update(
        phase=result.phase.value,
        accepted=result.accepted,
        evidence=result.evidence_status.value,
        gate=build_report(turn.ledger_path)["gate"]["decision"],
        intact=valid,
        usage=ledger_usage(ledger),
        repeated_reads_or_searches=repeated_lookups(events),
        tools=[(t["tool"], t["status"]) for t in receipts],
        clean=clean,
        changed=changed,
    )
    ok = clean and valid and result.accepted
    if test:
        target = objective.split("git add ")[1].split(" &&")[0]
        title = objective.split("git commit -m '")[1].split("'")[0]
        rc = check(repo, test)
        row.update(
            test=rc,
            passed=ok
            and rc == 0
            and head != base
            and head == result.finalize_sha
            and changed == [target]
            and git(repo, "log", "-1", "--format=%s") == title,
        )
    else:
        row.update(answer=result.answer[:600])
        if name == "github":
            row["passed"] = (
                None if ok and head == base else False
            )  # review the facts manually
        else:
            row["passed"] = (
                ok
                and head == base
                and not changed
                and result.answer.strip() == EXPECTED[name]
                and any(
                    t["status"] == "ok" and t["tool"] in ("read", "search")
                    for t in receipts
                )
            )
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "output", type=Path, help="A fresh directory outside the checkout"
    )
    parser.add_argument(
        "--runtime", type=Path, default=ROOT, help="Source of xenon and evals"
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Use your configured model. May incur charges.",
    )
    parser.add_argument(
        "--github",
        action="store_true",
        help="Include the public GitHub profile request",
    )
    args = parser.parse_args()
    sys.path.insert(0, str(args.runtime.resolve()))
    root = args.output.resolve()
    root.mkdir(parents=True)
    sys.dont_write_bytecode = True
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    with tempfile.TemporaryDirectory() as temp:
        os.environ.update(TEMP=temp, TMP=temp, TMPDIR=temp)
        for name in (
            "report",
            "trace",
            "sentence",
            *FIXTURES,
            "read",
            "find",
            "github",
            "missing",
        ):
            if name == "github" and not args.github:
                continue
            repo = root / name
            objective, test = prepare(name, repo)
            if test and check(repo, test) != 1:
                raise RuntimeError(f"{name}: regression already passes")
            row = (
                run(name, repo, objective, test)
                if args.live
                else {"objective": objective}
            )
            (root / (name + ".json")).write_text(
                json.dumps(row, ensure_ascii=False, indent=2), encoding="utf8"
            )
            print(name, row.get("passed", "prepared"), flush=True)


if __name__ == "__main__":
    main()
