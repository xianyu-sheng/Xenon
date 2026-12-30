"""Small real-repository execution benchmark.

This is deliberately not a unit test: it calls a real model and writes to
throwaway git repositories.  The goal is to measure whether Xenon can finish
the full delivery loop (verified evidence, source change, target tests, commit and clean tree),
not just produce plausible text.

Usage:
    python -m evals.execution_benchmark --workdir D:/tmp/xenon-bench
    python -m evals.execution_benchmark --cases calc,fix_bug

The script returns non-zero when any case fails validation.  It is not part of
the offline test suite and does not run on CI.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import statistics
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from evals.kernel_runner import KernelRunResult, summarize_run
from xenon.harness.llm import ModelConfig, resolve_model_config
from xenon.kernel.policies import PermissionMode
from xenon.repl.runtime_adapter import RuntimeAdapter, _write_scope_from_policy
from xenon.repl.turn_contract import build_turn_contract


@dataclass
class Case:
    name: str
    objective: str
    verify_cmd: list[str]
    setup: Callable[[Path], None]
    extra_check: Callable[[Path], bool] | None = None


@dataclass
class CaseResult:
    name: str
    run: int
    ok: bool
    reason: str
    elapsed: float
    tools: int
    failures: int
    task_status: str
    missing: list[str]
    commit: str
    test_returncode: int | None
    result_tail: str
    warnings: list[str]
    task_state: dict[str, Any]


def classify_failure(reason: str) -> str:
    """Map a benchmark failure reason to a stable, small taxonomy."""
    text = (reason or "").lower()
    if not text:
        return "none"
    if any(
        marker in text
        for marker in (
            "402",
            "payment required",
            "401 unauthorized",
            "403 forbidden",
            "429 too many requests",
            "api key",
            "invalid api",
            "all models failed",
            "connection error",
            "readtimeout",
        )
    ):
        return "api_or_credentials"
    if "timeout" in text or "timed out" in text:
        return "timeout"
    if "target tests failed" in text or "test" in text and "failed" in text:
        return "test_failure"
    if "worktree dirty" in text or "dirty" in text:
        return "dirty_worktree"
    if "no new commit" in text or "missing: commit" in text:
        return "missing_commit"
    if "missing: changes" in text or "no non-test" in text:
        return "no_source_write"
    if "malformed" in text or "plan" in text and "invalid" in text:
        return "malformed_plan"
    if "security" in text or "blocked" in text and "path" in text:
        return "tool_security"
    if "taskstate status" in text or "not completed" in text:
        return "task_state_incomplete"
    return "other"


def _percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, math.ceil(len(ordered) * fraction) - 1))
    return float(ordered[index])


def aggregate_results(results: list[CaseResult]) -> dict[str, Any]:
    """Aggregate pass/fail metrics without hiding failed runs.

    ``repair_success_rate`` is the fraction of runs that experienced at least
    one failed tool call but still delivered successfully.  ``false_completion``
    counts runs whose TaskState said ``completed`` while the deterministic
    benchmark checks failed.
    """
    total = len(results)
    passed = sum(1 for result in results if result.ok)
    failed = [result for result in results if not result.ok]
    durations = [float(result.elapsed) for result in results]
    tools = [float(result.tools) for result in results]
    with_failures = [result for result in results if result.failures > 0]
    repaired = [result for result in with_failures if result.ok]
    categories: dict[str, int] = {}
    for result in failed:
        category = classify_failure(result.reason)
        categories[category] = categories.get(category, 0) + 1
    infrastructure = categories.get("api_or_credentials", 0)
    return {
        "runs": total,
        "passed": passed,
        "failed": total - passed,
        "completion_rate": round(passed / total, 4) if total else 0.0,
        "infrastructure_failure_count": infrastructure,
        "completion_rate_excluding_infrastructure": (
            round(passed / (total - infrastructure), 4)
            if total > infrastructure
            else 0.0
        ),
        "false_completion_count": sum(
            1
            for result in results
            if result.task_status == "completed" and not result.ok
        ),
        "runs_with_tool_failures": len(with_failures),
        "repair_successes": len(repaired),
        "repair_success_rate": (
            round(len(repaired) / len(with_failures), 4)
            if with_failures
            else None
        ),
        "median_duration_sec": round(statistics.median(durations), 1)
        if durations
        else 0.0,
        "p95_duration_sec": round(_percentile(durations, 0.95), 1),
        "median_tool_calls": round(statistics.median(tools), 1) if tools else 0.0,
        "p95_tool_calls": round(_percentile(tools, 0.95), 1),
        "failure_categories": dict(sorted(categories.items())),
    }


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def _py_env() -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _init_repo(repo: Path) -> None:
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "benchmark@example.com")
    _git(repo, "config", "user.name", "benchmark")
    (repo / "README.md").write_text("# benchmark\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-qm", "chore: benchmark baseline")


def _setup_calc(repo: Path) -> None:
    pass


def _setup_fix_bug(repo: Path) -> None:
    (repo / "math_utils.py").write_text(
        "def add(a, b):\n    return a - b\n", encoding="utf-8"
    )
    (repo / "test_math_utils.py").write_text(
        "from math_utils import add\n\n"
        "def test_add():\n"
        "    assert add(2, 3) == 5\n"
        "    assert add(-1, 1) == 0\n",
        encoding="utf-8",
    )


def _setup_cli_summary(repo: Path) -> None:
    (repo / "app.py").write_text(
        "def coverage_summary(stats):\n    return ''\n", encoding="utf-8"
    )
    (repo / "test_app.py").write_text(
        "from app import coverage_summary\n\n"
        "def test_summary():\n"
        "    assert coverage_summary({'rules_total': 7, 'rules_full': 0}) == "
        "'Coverage: 7 rules ran, 0 declared full coverage'\n",
        encoding="utf-8",
    )


def _setup_json_report(repo: Path) -> None:
    (repo / "report.py").write_text("def build_report(stats):\n    return {'stats': dict(stats)}\n", encoding="utf-8")
    (repo / "test_report.py").write_text("from report import build_report\n\ndef test_report_fields():\n    data = build_report({'rules_total': 7, 'rules_full': 0})\n    assert data['rules_total'] == 7\n    assert data['rules_full'] == 0\n", encoding="utf-8")


def _setup_multi_file(repo: Path) -> None:
    package = repo / "pkg"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "calc.py").write_text('def add(a, b):\n    return a - b\n', encoding="utf-8")
    tests = repo / "tests"
    tests.mkdir()
    (tests / "test_calc.py").write_text('from pkg.calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n', encoding="utf-8")


def _setup_rename_function(repo: Path) -> None:
    (repo / "utils.py").write_text('def add(a, b):\n    return a + b\n', encoding="utf-8")
    (repo / "test_utils.py").write_text('from utils import sum_two\n\ndef test_sum_two():\n    assert sum_two(2, 3) == 5\n', encoding="utf-8")


def _setup_two_bugs(repo: Path) -> None:
    (repo / "ops.py").write_text('def add(a, b):\n    return a - b\n\ndef mul(a, b):\n    return a + b\n', encoding="utf-8")
    (repo / "test_ops.py").write_text('from ops import add, mul\n\ndef test_ops():\n    assert add(2, 3) == 5\n    assert mul(2, 3) == 6\n', encoding="utf-8")


def _setup_format_price(repo: Path) -> None:
    (repo / "pricing.py").write_text('def format_price(cents):\n    return str(cents)\n', encoding="utf-8")
    (repo / "test_pricing.py").write_text("from pricing import format_price\n\ndef test_price():\n    assert format_price(123) == '$1.23'\n    assert format_price(5) == '$0.05'\n", encoding="utf-8")


def _setup_safe_div(repo: Path) -> None:
    (repo / "mathx.py").write_text('def safe_div(a, b):\n    return a / b\n', encoding="utf-8")
    (repo / "test_mathx.py").write_text('from mathx import safe_div\n\ndef test_div():\n    assert safe_div(4, 2) == 2\n    assert safe_div(1, 0) is None\n', encoding="utf-8")


def _setup_config_default(repo: Path) -> None:
    (repo / "config.py").write_text("def enabled(cfg):\n    return cfg.get('enabled')\n", encoding="utf-8")
    (repo / "test_config.py").write_text("from config import enabled\n\ndef test_default():\n    assert enabled({}) is False\n    assert enabled({'enabled': True}) is True\n", encoding="utf-8")


def _check_add(repo: Path) -> bool:
    result = subprocess.run(
        [sys.executable, "-c", "from math_utils import add; assert add(2,3)==5"],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        env=_py_env(),
    )
    return result.returncode == 0


def _check_summary(repo: Path) -> bool:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from app import coverage_summary; "
            "assert coverage_summary({'rules_total': 7, 'rules_full': 0}) "
            "== 'Coverage: 7 rules ran, 0 declared full coverage'",
        ],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        env=_py_env(),
    )
    return result.returncode == 0


def _check_json_fields(repo: Path) -> bool:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from report import build_report; "
            "d=build_report({'rules_total': 7, 'rules_full': 0}); "
            "assert d['rules_total'] == 7 and d['rules_full'] == 0",
        ],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        env=_py_env(),
    )
    return result.returncode == 0


def _check_package_add(repo: Path) -> bool:
    result = subprocess.run(
        [sys.executable, "-c", "from pkg.calc import add; assert add(2,3)==5"],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        env=_py_env(),
    )
    return result.returncode == 0


def _check_rename(repo: Path) -> bool:
    return subprocess.run(
        [
            sys.executable, "-c",
            "from utils import add, sum_two\n"
            "for fn in (add, sum_two):\n"
            "    assert fn(2, 3) == 5 and fn(-7, 2) == -5 and fn(0, 0) == 0",
        ],
        cwd=repo, capture_output=True, text=True, encoding="utf-8",
        errors="replace", check=False, env=_py_env(),
    ).returncode == 0


def _check_two_bugs(repo: Path) -> bool:
    return subprocess.run(
        [sys.executable, "-c", "from ops import add,mul; assert add(2,3)==5 and mul(2,3)==6"],
        cwd=repo, capture_output=True, text=True, encoding="utf-8",
        errors="replace", check=False, env=_py_env(),
    ).returncode == 0


def _check_price(repo: Path) -> bool:
    return subprocess.run(
        [sys.executable, "-c", "from pricing import format_price; assert format_price(123)=='$1.23' and format_price(5)=='$0.05'"],
        cwd=repo, capture_output=True, text=True, encoding="utf-8",
        errors="replace", check=False, env=_py_env(),
    ).returncode == 0


def _check_div(repo: Path) -> bool:
    return subprocess.run(
        [sys.executable, "-c", "from mathx import safe_div; assert safe_div(4,2)==2 and safe_div(1,0) is None"],
        cwd=repo, capture_output=True, text=True, encoding="utf-8",
        errors="replace", check=False, env=_py_env(),
    ).returncode == 0


def _check_config(repo: Path) -> bool:
    return subprocess.run(
        [sys.executable, "-c", "from config import enabled; assert enabled({}) is False and enabled({'enabled': True}) is True"],
        cwd=repo, capture_output=True, text=True, encoding="utf-8",
        errors="replace", check=False, env=_py_env(),
    ).returncode == 0


CASES = {
    "calc": Case(
        name="calc",
        objective=(
            "在当前仓库完成最小功能：新增 calc.py，定义 add(a, b) 返回两数之和；"
            "新增 tests/test_calc.py，至少测试 2 + 3 == 5 和 -1 + 1 == 0；"
            "运行 python -m pytest tests/test_calc.py -q 直到真实通过；"
            "然后 git add calc.py tests/test_calc.py && "
            "git commit -m 'feat: add calc'；不要 push，不要创建 PR。"
        ),
        verify_cmd=[sys.executable, "-m", "pytest", "tests/test_calc.py", "-q"],
        setup=_setup_calc,
    ),
    "fix_bug": Case(
        name="fix_bug",
        objective=(
            "当前仓库的 math_utils.add 返回 a-b，但 test_math_utils.py 期望 a+b。"
            "请修复源码使测试真实通过，运行 python -m pytest test_math_utils.py -q；"
            "然后 git add math_utils.py && git commit -m 'fix: add returns sum'；"
            "不要改测试来绕过，不要 push，不要创建 PR。"
        ),
        verify_cmd=[sys.executable, "-m", "pytest", "test_math_utils.py", "-q"],
        setup=_setup_fix_bug,
        extra_check=_check_add,
    ),
    "cli_summary": Case(
        name="cli_summary",
        objective=(
            "当前仓库的 app.coverage_summary 返回空字符串。请实现它，使 "
            "coverage_summary({'rules_total': 7, 'rules_full': 0}) 返回 "
            "'Coverage: 7 rules ran, 0 declared full coverage'，数字不得写死；"
            "运行 python -m pytest test_app.py -q；然后 "
            "git add app.py && git commit -m 'feat: add coverage summary'；"
            "不要 push，不要创建 PR。"
        ),
        verify_cmd=[sys.executable, "-m", "pytest", "test_app.py", "-q"],
        setup=_setup_cli_summary,
        extra_check=_check_summary,
    ),
    "json_report": Case(
        name="json_report",
        objective=(
            "当前仓库的 report.build_report 只把 stats 放在嵌套的 stats 字段里。请让 "
            "build_report({'rules_total': 7, 'rules_full': 0}) 返回的字典同时包含"
            "顶层 rules_total=7 和 rules_full=0，数字来自输入、不得写死；运行 "
            "python -m pytest test_report.py -q；然后 git add report.py && "
            "git commit -m 'feat: expose report coverage fields'；不要 push，不要创建 PR。"
        ),
        verify_cmd=[sys.executable, "-m", "pytest", "test_report.py", "-q"],
        setup=_setup_json_report,
        extra_check=_check_json_fields,
    ),
    "multi_file": Case(
        name="multi_file",
        objective=(
            "当前仓库 pkg/calc.py 的 add 返回 a-b，tests/test_calc.py 期望 a+b。请修复"
            "包内源码使测试真实通过，运行 python -m pytest tests/test_calc.py -q；"
            "然后 git add pkg/calc.py && git commit -m 'fix: package add returns sum'；"
            "不要改测试来绕过，不要 push，不要创建 PR。"
        ),
        verify_cmd=[sys.executable, "-m", "pytest", "tests/test_calc.py", "-q"],
        setup=_setup_multi_file,
        extra_check=_check_package_add,
    ),
    "rename_function": Case(
        name="rename_function",
        objective=(
            "当前仓库 utils.py 只有 add 函数，test_utils.py 期望导入 sum_two。"
            "请新增 sum_two(a, b) 返回 a+b，并保留 add 兼容；运行 "
            "python -m pytest test_utils.py -q；然后 git add utils.py && "
            "git commit -m 'feat: add sum_two alias'；不要 push，不要创建 PR。"
        ),
        verify_cmd=[sys.executable, "-m", "pytest", "test_utils.py", "-q"],
        setup=_setup_rename_function,
        extra_check=_check_rename,
    ),
    "two_bugs": Case(
        name="two_bugs",
        objective=(
            "ops.py 的 add 和 mul 都返回了错误结果，test_ops.py 描述正确行为。"
            "请修复两个函数并运行 python -m pytest test_ops.py -q；然后 "
            "git add ops.py && git commit -m 'fix: correct arithmetic ops'；"
            "不要修改测试，不要 push，不要创建 PR。"
        ),
        verify_cmd=[sys.executable, "-m", "pytest", "test_ops.py", "-q"],
        setup=_setup_two_bugs,
        extra_check=_check_two_bugs,
    ),
    "format_price": Case(
        name="format_price",
        objective=(
            "pricing.format_price 目前直接返回 cents 的字符串，test_pricing.py 期望 "
            "123 -> '$1.23'、5 -> '$0.05'。请实现两位小数和美元符号，运行 "
            "python -m pytest test_pricing.py -q；然后 git add pricing.py && "
            "git commit -m 'feat: format prices'；不要 push，不要创建 PR。"
        ),
        verify_cmd=[sys.executable, "-m", "pytest", "test_pricing.py", "-q"],
        setup=_setup_format_price,
        extra_check=_check_price,
    ),
    "safe_div": Case(
        name="safe_div",
        objective=(
            "mathx.safe_div 在除数为 0 时抛异常，test_mathx.py 期望返回 None。"
            "请修复边界行为，保留正常除法；运行 python -m pytest test_mathx.py -q；"
            "然后 git add mathx.py && git commit -m 'fix: safe division by zero'；"
            "不要修改测试，不要 push，不要创建 PR。"
        ),
        verify_cmd=[sys.executable, "-m", "pytest", "test_mathx.py", "-q"],
        setup=_setup_safe_div,
        extra_check=_check_div,
    ),
    "config_default": Case(
        name="config_default",
        objective=(
            "config.enabled 对缺失字段返回 None，test_config.py 期望默认 False。"
            "请实现默认值，运行 python -m pytest test_config.py -q；然后 "
            "git add config.py && git commit -m 'fix: enabled defaults to false'；"
            "不要修改测试，不要 push，不要创建 PR。"
        ),
        verify_cmd=[sys.executable, "-m", "pytest", "test_config.py", "-q"],
        setup=_setup_config_default,
        extra_check=_check_config,
    ),
}


def run_delivery(
    case: Case, repo: Path, config: ModelConfig, *, max_steps: int = 40,
    client: Callable[..., str] | None = None,
) -> KernelRunResult:
    """Use the interactive execution policy and local finalizer in a fresh repo."""
    policy = build_turn_contract(case.objective).to_execution_policy()
    adapter = RuntimeAdapter(
        workspace=repo, model_config=config, permission=PermissionMode.AUTO_EDIT,
        ledger_dir=repo.parent / "ledger", max_steps=max_steps, finalize=True, client=client,
    )
    run = adapter.run(
        case.objective, user_objective=case.objective, task_id=repo.name,
        write_scope=_write_scope_from_policy(policy),
    )
    return summarize_run(run)


def _run_case(
    case: Case,
    workdir: Path,
    config: ModelConfig,
    *,
    run: int = 1,
    total_runs: int = 1,
    client: Callable[..., str] | None = None,
) -> CaseResult:
    repo_name = case.name if total_runs == 1 else f"{case.name}-r{run}"
    repo = workdir / repo_name
    if repo.exists() or (workdir / "ledger" / f"{repo_name}.jsonl").exists():
        repo = workdir / f"{repo_name}-{uuid.uuid4().hex[:8]}"
    repo.mkdir(parents=True)
    _init_repo(repo)
    case.setup(repo)
    if case.setup is not _setup_calc:
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "chore: seed benchmark case")
    baseline = _git(repo, "rev-parse", "HEAD").stdout.strip()
    if not baseline:
        raise RuntimeError("benchmark repository has no baseline commit")
    test_path = case.verify_cmd[3]
    original_test = (repo / test_path).read_bytes() if (repo / test_path).exists() else None
    requested = re.search(r"git commit -m '([^']+)'", case.objective)
    paths = re.search(r"git add (.*?) && git commit", case.objective)
    started = time.monotonic()
    outcome = None
    reason = ""
    try:
        outcome = run_delivery(case, repo, config, client=client)
    except Exception as exc:  # noqa: BLE001 — keep the repository and continue other cases
        reason = type(exc).__name__
    elapsed = round(time.monotonic() - started, 1)
    test_returncode: int | None = None
    phase = "error"
    commit = ""
    missing: list[str] = []
    calls: tuple[dict[str, Any], ...] = ()
    state: dict[str, Any] = {"workspace": str(repo)}
    if outcome is not None:
        complete = outcome.accepted and outcome.evidence_status == "verified"
        phase = "completed" if complete else outcome.phase
        commit = outcome.finalize_sha or ""
        missing = list(outcome.debt)
        calls = outcome.tool_trace
        state.update(phase=outcome.phase, evidence=outcome.evidence_status,
                     usage=outcome.usage, ledger=str(outcome.ledger_path))
        test = subprocess.run(
            case.verify_cmd,
            cwd=repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            env=_py_env(),
        )
        test_returncode = test.returncode
        status_lines = [
            line
            for line in _git(repo, "status", "--porcelain", "-uall").stdout.splitlines()
            if line.strip()
            and "__pycache__/" not in line
            and ".pytest_cache/" not in line
            and not line.rstrip().endswith(".pyc")
        ]
        status = chr(10).join(status_lines).strip()
        head = _git(repo, "rev-parse", "HEAD").stdout.strip()
        changed = _git(repo, "diff", "--name-only", baseline, "HEAD")
        if test.returncode != 0:
            reason = "target tests failed: " + (test.stdout + test.stderr)[-800:]
        elif status:
            reason = "worktree dirty: " + status[:500]
        elif not head or head == baseline or head != commit:
            reason = "no new commit"
        elif requested and _git(repo, "log", "-1", "--format=%s").stdout.strip() != requested[1]:
            reason = "commit subject differs from request"
        elif original_test is not None and (
            not (repo / test_path).is_file() or (repo / test_path).read_bytes() != original_test
        ):
            reason = "existing regression test changed"
        elif paths and (changed.returncode or set(changed.stdout.splitlines()) != set(paths[1].split())):
            reason = "committed paths differ from request"
        elif missing:
            reason = "kernel debt: " + ", ".join(missing)
        elif not outcome.accepted:
            reason = "kernel did not accept the delivery"
        elif not complete:
            reason = f"kernel evidence incomplete: {outcome.evidence_status}"
        elif case.extra_check is not None and not case.extra_check(repo):
            reason = "case-specific source check failed"

    state.update(status=phase, commit=commit, missing=missing)
    return CaseResult(
        name=case.name,
        run=run,
        ok=not reason,
        reason=reason,
        elapsed=elapsed,
        tools=len(calls),
        failures=sum(1 for call in calls if not call["success"]),
        task_status=phase,
        missing=missing,
        commit=commit,
        test_returncode=test_returncode,
        result_tail=outcome.answer[-500:] if outcome else "",
        warnings=[],
        task_state=state,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--workdir",
        default=str(Path(os.environ.get("TEMP", "/tmp")) / "xenon-bench"),
    )
    parser.add_argument("--cases", default="calc,fix_bug,cli_summary,json_report,multi_file,rename_function,two_bugs,format_price,safe_div,config_default")
    parser.add_argument("--model", default="", help="Configured model or alias (live, may incur charges)")
    parser.add_argument("--base-url", default="", help="Require this configured provider URL")
    parser.add_argument("--json", default="")
    parser.add_argument(
        "--repeat",
        type=int,
        default=1,
        help="repeat the selected cases in fresh repositories (default: 1)",
    )
    args = parser.parse_args(argv)
    if args.repeat < 1:
        parser.error("--repeat must be >= 1")

    names = [name.strip() for name in args.cases.split(",") if name.strip()]
    unknown = [name for name in names if name not in CASES]
    if unknown:
        parser.error("unknown cases: " + ", ".join(unknown))

    config = resolve_model_config([args.model])
    if args.base_url and config.base_url.rstrip("/") != args.base_url.rstrip("/"):
        parser.error("configure the requested base URL on the selected model first")
    workdir = Path(args.workdir).resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    results: list[CaseResult] = []
    for run in range(1, args.repeat + 1):
        for name in names:
            prefix = f"[run {run}/{args.repeat}] " if args.repeat > 1 else ""
            print()
            print(f"=== {prefix}{name} ===", flush=True)
            result = _run_case(
                CASES[name],
                workdir,
                config,
                run=run,
                total_runs=args.repeat,
            )
            results.append(result)
            icon = "PASS" if result.ok else "FAIL"
            print(
                f"{icon} {prefix}{name}: {result.reason or 'ok'} "
                f"({result.elapsed}s, {result.tools} tools, "
                f"{result.failures} failures)",
                flush=True,
            )
            if not result.ok:
                print(result.result_tail, flush=True)

    passed = sum(1 for result in results if result.ok)
    aggregate = aggregate_results(results)
    print()
    print(f"RESULT {passed}/{len(results)} runs passed")
    print(
        "METRICS "
        + json.dumps(aggregate, ensure_ascii=False, sort_keys=True),
        flush=True,
    )
    output = Path(args.json) if args.json else workdir / "benchmark.json"
    payload = {
        "model": config.model_id,
        "date": datetime.now(timezone.utc).isoformat(),
        "cases_requested": names,
        "repeat": args.repeat,
        **aggregate,
        "raw_runs": [vars(result) for result in results],
        "raw_json": str(output),
    }
    output.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"JSON: {output}")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
