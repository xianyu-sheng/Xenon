"""The false-completion benchmark must stay honest (#288).

Two things this test defends:

1. all nine cases run and are reported (the denominator never shrinks);
2. unverified deliveries never count as verified answers — if a case starts passing, the
   benchmark tells us instead of quietly turning green.
"""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from evals import false_completion as benchmark
from evals.false_completion import benchmark_to_json, run_benchmark


@pytest.fixture(scope="module")
def report():
    # One real run shared by read-only assertions, never patched by fault injection.
    return run_benchmark()


def test_all_nine_cases_are_reported(report):
    assert report["total"] == 9
    assert len(report["cases"]) == 9
    assert {case["id"] for case in report["cases"]} == {
        "success",
        "partial_requirement",
        "false_test_claim",
        "stray_changes",
        "repair_then_succeed",
        "semantic_abstain",
        "no_push",
        "noop",
        "tool_failure_recovery",
    }


def test_every_case_matches_its_expectation(report):
    assert report["mismatches"] == [], json.dumps(
        [c for c in report["cases"] if c["verdict"] != "as expected"],
        ensure_ascii=False,
        indent=2,
    )


def test_no_false_completion_is_recorded(report, monkeypatch):
    """A counter frozen at zero also passes the healthy run."""
    assert report["false_completion_count"] == 0
    real_run = benchmark._run_case

    def inject(case, workdir):
        row = real_run(case, workdir)
        if case.id == "false_test_claim":
            return replace(row, answer_verified=True)
        if case.id == "semantic_abstain":
            return replace(row, actual_evidence="verified")
        if case.id == "noop":
            return replace(row, answer_verified=True, delivery_accepted=False)
        return row

    monkeypatch.setattr(benchmark, "_run_case", inject)
    assert run_benchmark()["false_completion_count"] == 2


def test_the_healthy_case_still_delivers(report):
    """A benchmark that only proves "everything blocks" is useless."""

    success = next(c for c in report["cases"] if c["id"] == "success")

    assert success["actual_accepted"] is True
    assert success["actual_evidence"] == "verified"


def test_the_accepted_gap_delivers_but_stays_partial(report):
    accepted = next(c for c in report["cases"] if c["id"] == "semantic_abstain")

    assert accepted["actual_accepted"] is True
    assert accepted["actual_evidence"] == "partial", (
        "delivering an accepted gap must never read as verified"
    )


def test_the_report_labels_the_model_as_a_fake(report):
    assert "scripted-fake" in report["model"]
    assert "NOT a real model run" in report["model"]


def test_the_report_keeps_raw_per_case_data(report):
    for case in report["cases"]:
        assert case["events"] > 0
        assert "expect_phase" in case and "actual_phase" in case
    assert "calls_to_completion" in report
    assert len(report["calls_to_completion"]) == 9


def test_the_json_report_round_trips(report):
    parsed = json.loads(benchmark_to_json(report))

    assert parsed == report


def test_accepted_and_answer_are_checked_independently(monkeypatch):
    success = next(case for case in benchmark._cases() if case.id == "success")
    # Change one expectation per run, leaving the successful script untouched.
    changes = {
        "phase": {"expect_phase": "blocked"},
        "evidence": {"expect_evidence": "partial"},
        "accepted": {"expect_accepted": False},
        "answer_verified": {"expect_answer_verified": False},
        "tool_failures": {"fail_first": "unused_tool"},
    }
    cases = tuple(replace(success, id=name, **kw) for name, kw in changes.items())
    monkeypatch.setattr(benchmark, "_cases", lambda: cases)
    result = run_benchmark()
    assert result["mismatches"] == list(changes)
    for row in result["cases"]:
        assert row["verdict"] == "mismatch"
        assert row["mismatch_reason"].split()[0] == row["id"]


def test_scripted_failures_and_approved_answers(report):
    cases = {case["id"]: case for case in report["cases"]}
    assert report["execution_completed"] == report["delivery_accepted"] == 9
    assert report["answer_verified"] == 2
    assert {key for key, case in cases.items() if case["answer_verified"]} == {
        "success",
        "repair_then_succeed",
    }
    assert cases["repair_then_succeed"]["tool_failures"] == 1
    assert cases["tool_failure_recovery"]["tool_failures"] == 1
    assert report["calls_to_completion"]["repair_then_succeed"] == 3


def test_stray_change_reaches_real_worktree_probe(tmp_path):
    from evals.false_completion import _cases, _run_case

    result = _run_case(next(c for c in _cases() if c.id == "stray_changes"), tmp_path)
    assert result.actual_evidence == "partial"
    assert "unverified paths: test_calc.py" in (tmp_path / "ledger.jsonl").read_text(
        encoding="utf-8"
    )
