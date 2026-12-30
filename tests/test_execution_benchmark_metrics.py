"""Offline aggregation contract for the live execution benchmark."""

from __future__ import annotations

from evals.execution_benchmark import CaseResult, aggregate_results, classify_failure


def _result(**updates) -> CaseResult:
    data = dict(
        name="calc",
        run=1,
        ok=True,
        reason="",
        elapsed=10.0,
        tools=5,
        failures=0,
        task_status="completed",
        missing=[],
        commit="abc1234",
        test_returncode=0,
        result_tail="",
        warnings=[],
        task_state={},
    )
    data.update(updates)
    return CaseResult(**data)


def test_empty_aggregate_is_zero_and_does_not_divide_by_zero() -> None:
    metrics = aggregate_results([])

    assert metrics["runs"] == 0
    assert metrics["completion_rate"] == 0.0
    assert metrics["repair_success_rate"] is None
    assert metrics["median_duration_sec"] == 0.0
    assert metrics["failure_categories"] == {}


def test_mixed_aggregate_keeps_failed_runs_in_denominator() -> None:
    results = [
        _result(run=1, elapsed=10.0, tools=4, failures=1),
        _result(
            run=2,
            ok=False,
            reason="worktree dirty: mathx.py",
            elapsed=20.0,
            tools=8,
            failures=0,
            task_status="active",
        ),
        _result(
            run=3,
            ok=False,
            reason="target tests failed: 1 failed",
            elapsed=30.0,
            tools=6,
            failures=2,
            task_status="completed",
        ),
    ]

    metrics = aggregate_results(results)

    assert metrics["runs"] == 3
    assert metrics["passed"] == 1
    assert metrics["failed"] == 2
    assert metrics["completion_rate"] == 0.3333
    assert metrics["false_completion_count"] == 1
    assert metrics["runs_with_tool_failures"] == 2
    assert metrics["repair_successes"] == 1
    assert metrics["repair_success_rate"] == 0.5
    assert metrics["median_duration_sec"] == 20.0
    assert metrics["median_tool_calls"] == 6.0
    assert metrics["failure_categories"] == {
        "dirty_worktree": 1,
        "test_failure": 1,
    }


def test_p95_uses_nearest_rank_without_hiding_outliers() -> None:
    results = [_result(run=i, elapsed=float(i), tools=i) for i in range(1, 21)]

    metrics = aggregate_results(results)

    assert metrics["p95_duration_sec"] == 19.0
    assert metrics["p95_tool_calls"] == 19.0


def test_failure_taxonomy_is_stable() -> None:
    assert classify_failure("TaskState missing: changes") == "no_source_write"
    assert classify_failure("worktree dirty: calc.py") == "dirty_worktree"
    assert classify_failure("no new commit") == "missing_commit"
    assert classify_failure("target tests failed: 1 failed") == "test_failure"
    assert classify_failure("SecurityError: path escape") == "tool_security"
    assert classify_failure("command timed out") == "timeout"
    assert (
        classify_failure("402 Payment Required for https://api.deepseek.com")
        == "api_or_credentials"
    )
    assert classify_failure("TaskState status: active") == "task_state_incomplete"
    assert classify_failure("") == "none"


def test_infrastructure_failures_are_visible_but_not_hidden_from_denominator() -> None:
    results = [
        _result(run=1),
        _result(
            run=2,
            ok=False,
            reason="402 Payment Required: https://api.deepseek.com",
            task_status="active",
        ),
    ]

    metrics = aggregate_results(results)

    assert metrics["completion_rate"] == 0.5
    assert metrics["infrastructure_failure_count"] == 1
    assert metrics["completion_rate_excluding_infrastructure"] == 1.0
    assert metrics["failure_categories"] == {"api_or_credentials": 1}


def test_delivery_checks_real_head_subject_and_original_test(tmp_path, monkeypatch):
    from pathlib import Path

    from evals import execution_benchmark as bench
    from evals.kernel_runner import KernelRunResult
    from xenon.harness.llm import ModelConfig
    from xenon.kernel.contracts import EvidenceStatus

    incomplete = [s.value for s in EvidenceStatus if s is not EvidenceStatus.VERIFIED]

    def deliver(case, repo, config, **kwargs):
        (repo / "math_utils.py").write_text("def add(a,b): return a+b\n")
        if scenario == "weakened":
            (repo / "test_math_utils.py").write_text("def test_add(): pass\n")
        if scenario == "unrelated":
            (repo / "other.py").write_text("x = 1\n")
        bench._git(repo, "add", "-A")
        title = "other" if scenario == "wrong title" else "fix: add returns sum"
        bench._git(repo, "commit", "-qm", title)
        return KernelRunResult(
            answer="", accepted=scenario != "aborted",
            phase="aborted" if scenario == "aborted" else "finalized",
            tool_trace=(), ledger_path=repo.parent / "test.jsonl",
            finalize_sha=bench._git(repo, "rev-parse", "HEAD").stdout.strip(),
            debt=(), evidence_status=scenario if scenario in incomplete else "verified", usage=None,
        )

    monkeypatch.setattr(bench, "run_delivery", deliver)
    cwd = Path.cwd()
    rows = []
    for scenario in ("valid", "weakened", "wrong title", "aborted", "unrelated", *incomplete):
        row = bench._run_case(bench.CASES["fix_bug"], tmp_path, ModelConfig("test/fake"))
        assert row.ok == (scenario == "valid"), row
        if scenario in incomplete:
            assert row.task_status == "finalized"
            assert row.task_state["evidence"] == scenario
            assert row.reason == f"kernel evidence incomplete: {scenario}"
            assert row.commit
        else:
            assert (row.task_status == "completed") == (scenario != "aborted")
        rows.append(row)
        assert row.test_returncode == 0
        assert Path.cwd() == cwd
    assert len(list(tmp_path.glob("*/.git"))) == len(rows)
    metrics = aggregate_results(rows)
    assert metrics["passed"] == 1
    assert metrics["failed"] == len(rows) - 1
    assert metrics["false_completion_count"] == 3


def test_alias_task_requires_both_public_functions(tmp_path):
    from evals.execution_benchmark import _check_rename

    source = tmp_path / "utils.py"
    for program in (
        "def sum_two(a, b): return a + b\n",
        "def add(a, b): return 5\nsum_two = add\n",
        "def add(a, b): return a - b\ndef sum_two(a, b): return a + b\n",
    ):
        source.write_text(program, encoding="utf-8")
        assert not _check_rename(tmp_path)
    source.write_text("def add(a, b): return a + b\nsum_two = add\n", encoding="utf-8")
    assert _check_rename(tmp_path)


def test_real_failed_test_then_verified_repair(tmp_path):
    from evals.execution_trace import bench, exercise

    row = exercise(bench.CASES["fix_bug"], tmp_path, retry=True)
    assert row["expected_result"], (row.get("evidence"), row.get("gate"), row.get("error"))

    from dataclasses import replace

    from xenon.kernel.claim_recovery import recovered_tests
    from xenon.ledger.store import Ledger
    from xenon.report import build_report, render_comment, render_markdown

    path = tmp_path / "ledger" / "fix_bug.jsonl"
    report = build_report(path)
    assert "重新验证通过" in render_comment(report)
    assert "passed on retry" in render_markdown(report)
    events = Ledger.open(path).read()
    assert len(recovered_tests(events)) == 1
    assert sum(tool == "test" and status == "failed" for _, _, tool, status in row["trace"]) == 2

    def last(kind):
        return next(e for e in reversed(events)
                    if e.kind.value == kind and e.payload.get("claim_id") == "t")

    proposed, bound = last("claim_proposed"), last("claim_resolved")
    for original, changes in [
        (proposed, dict(target="test_other.py")),
        (proposed, dict(expect={"min_passed": 2})),
        (proposed, dict(kind="file_changed")),
        (bound, dict(fact_ids=["unrelated"])),
        (bound, dict(status="unresolved")),
    ]:
        altered = replace(original, payload={**original.payload, **changes})
        assert not recovered_tests([altered if e is original else e for e in events])
    assert not recovered_tests([*events, bound])
    assert not recovered_tests([e for e in events if e.payload.get("decision") != "start_next_plan_round"])
    assert not recovered_tests([e for e in events if e.payload.get("receipt", {}).get("tool") != "test"])
