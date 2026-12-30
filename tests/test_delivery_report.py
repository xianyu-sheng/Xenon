"""Delivery report v0: the artifact a reviewer reads (#423)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Sequence

import pytest

from xenon.ledger.events import EventKind, EventSource
from xenon.ledger.store import Ledger
from xenon.replay import resolve_ledger
from xenon.report import build_report, render_markdown


def _ledger(tmp_path: Path) -> Path:
    path = tmp_path / "t1.jsonl"
    ledger = Ledger(path, "t1")
    ledger.append(
        EventKind.TASK_STARTED,
        EventSource.RUNTIME,
        {
            "task_id": "t1",
            "objective": f"fix {Path.home()}/secret and ghp_{'a' * 24}",
            "user_objective": "fix the calculator",
            "workspace": str(tmp_path),
            "constraints": ["runtime:kernel", "model:test/fake"],
            "mode": "auto",
            "obligations": [{"id": "o1", "kind": "file_changed"}],
        },
    )
    ledger.append(
        EventKind.CLAIM_PROPOSED,
        EventSource.LLM,
        {
            "claim_id": "claim-1",
            "kind": "file_changed",
            "target": "calc/add.py",
            "source": "llm",
        },
    )
    ledger.append(
        EventKind.CLAIM_RESOLVED,
        EventSource.GATE,
        {
            "claim_id": "claim-1",
            "status": "unresolved",
            "reason": "no matching receipt",
            "fact_ids": [],
        },
    )
    ledger.append(
        EventKind.STEP_VERDICT,
        EventSource.GATE,
        {
            "obligation_id": "o1",
            "stage": "v1",
            "status": "violated",
            "reason": "expected a write, saw none",
        },
    )
    ledger.append(
        EventKind.DEBT_OPENED,
        EventSource.GATE,
        {
            "obligation_id": "o1",
            "stage": "v1",
            "kind": "file_changed",
            "target": "calc/add.py",
            "reason": "expected a write, saw none",
            "attempts": 1,
        },
    )
    ledger.append(
        EventKind.TOOL_RECEIPT,
        EventSource.TOOL,
        {
            "fact_ids": [],
            "receipt": {
                "tool": "bash",
                "status": "ok",
                "effects": [
                    {
                        "type": "test_run",
                        "command": "python -m pytest -q",
                        "target": "tests",
                        "passed": 2,
                        "failed": 0,
                        "errors": 0,
                        "skipped": 0,
                        "exit_code": 0,
                    }
                ],
            },
        },
    )
    ledger.append(
        EventKind.FINALIZE_STARTED,
        EventSource.RUNTIME,
        {"verified_paths": [], "unverified_paths": ["calc/add.py"], "commit": ""},
    )
    ledger.append(
        EventKind.DELIVERED,
        EventSource.RUNTIME,
        {"answer": "done, allegedly", "claims": []},
    )
    ledger.append(
        EventKind.FINALIZED,
        EventSource.RUNTIME,
        {"commit": "", "evidence_status": "partial"},
    )
    return path


def test_report_separates_receipt_evidence_from_answer_evidence(
    tmp_path: Path,
) -> None:
    report = build_report(_ledger(tmp_path))

    assert report["status"]["evidence_status"] == "partial"
    assert report["status"]["answer_verified"] is False
    assert report["claims"][0]["status"] == "unresolved"
    # A violated verdict is unfinished work, not a contradiction.
    assert {item["kind"] for item in report["contradictions"]} == {
        "claim_not_bound"
    }
    assert report["gaps"][0]["id"] == "o1"
    assert report["tools"]["tests"][0]["passed"] == 2
    assert report["integrity"]["valid"] is True

    # Isolate each disqualifier. The mixed fixture above would still fail if
    # any one of these checks disappeared.
    for label, event in {
        "gap": (EventKind.DEBT_OPENED, EventSource.GATE, {"obligation_id": "pending"}),
        "unfinished": (EventKind.TOOL_STARTED, EventSource.RUNTIME, {"call_id": "other", "tool": "edit"}),
        "correction": (EventKind.USER_INPUT, EventSource.USER, {"kind": "correction", "target_seq": 900}),
        "blank": None,
    }.items():
        folder = tmp_path / label
        folder.mkdir()
        path = _bound_delivery(
            folder, "verified", before_delivery=event, answer="  " if label == "blank" else "done"
        )
        report = build_report(path)
        assert report["integrity"]["valid"] and report["status"]["delivered"]
        assert report["claims"][0]["status"] == "bound"
        assert not report["status"]["answer_verified"], label


def test_report_redacts_home_and_tokens(tmp_path: Path) -> None:
    report = build_report(_ledger(tmp_path))
    objective = report["task"]["objective"]
    assert str(Path.home()) not in objective
    assert "ghp_" not in objective
    assert "[redacted]" in objective


def test_markdown_states_answer_is_unverified(tmp_path: Path) -> None:
    text = render_markdown(build_report(_ledger(tmp_path)))
    assert "**Claims:** 1" in text
    assert "**Answer:** `unverified`" in text
    assert "Where claims and facts disagree" in text


def test_resolve_ledger_finds_repl_subdirectory(tmp_path: Path) -> None:
    target = tmp_path / "repl" / "repl-abc.jsonl"
    target.parent.mkdir(parents=True)
    target.write_text("", encoding="utf-8")
    assert resolve_ledger("repl-abc", root=tmp_path) == target


def test_report_is_deterministic_for_the_same_ledger(tmp_path: Path) -> None:
    path = _ledger(tmp_path)
    first = json.dumps(build_report(path), sort_keys=True, ensure_ascii=False)
    second = json.dumps(build_report(path), sort_keys=True, ensure_ascii=False)
    assert first == second


def test_comment_form_leads_with_a_verdict() -> None:
    from xenon.report import render_comment

    report = {
        "task": {"id": "t1", "model": "m", "objective": "o"},
        "status": {
            "evidence_status": "partial",
            "answer_verified": False,
            "delivered": False,
            "commit": "",
        },
        "integrity": {"valid": True, "events": 3, "last_hash": "abc"},
        "tools": {"calls": 2, "failures": 1, "tests": [
            {"passed": 1, "failed": 0, "command": "pytest", "exit_code": 0}
        ]},
        "delivery": {},
        "claims": [
            {"kind": "file_changed", "target": "a.py", "status": "unresolved"},
        ],
        "contradictions": [],
        "gaps": [{"id": "o1", "reason": "no changed file fact"}],
        "replay": {"ledger": "x.jsonl", "command": "xenon replay t1"},
        "limits": {"note": "n"},
    }
    text = render_comment(report)
    assert text.startswith("### ⚠️")
    assert "绑定失败 1 条" in text
    assert "1 passed" in text
    assert "no changed file fact" in text
    assert "<details>" in text


def test_cli_report_writes_the_artifact(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from xenon.main import _cmd_report

    path = _ledger(tmp_path)
    out = tmp_path / "reports"
    code = _cmd_report(
        str(path), SimpleNamespace(json=False, out=str(out))
    )
    assert code == 0
    assert (out / f"{path.stem}.report.md").is_file()
    assert "Delivery Report" in (out / f"{path.stem}.report.md").read_text(
        encoding="utf-8"
    )


def test_gate_passes_only_when_every_obligation_is_met() -> None:
    from xenon.report import gate_verdict

    verdict = gate_verdict(
        evidence_status="verified",
        answer_verified=True,
        contradictions=(),
        gaps=(),
        integrity_valid=True,
        delivered=True,
    )
    assert verdict["decision"] == "pass"
    assert verdict["reasons"] == []


def test_gate_blocks_a_claim_the_facts_refuse() -> None:
    """A contradiction is not "unfinished" — it is a claim that is wrong."""
    from xenon.report import gate_verdict

    verdict = gate_verdict(
        evidence_status="contradicted",
        answer_verified=False,
        contradictions=({"kind": "claim_not_bound"},),
        gaps=(),
        integrity_valid=True,
        delivered=True,
    )
    assert verdict["decision"] == "block"
    assert any("do not support" in item for item in verdict["reasons"])


def test_gate_blocks_an_unsound_ledger_even_when_nothing_else_is_wrong() -> None:
    """Everything downstream reads the ledger; if it does not verify, nothing
    drawn from it can be acted on."""
    from xenon.report import gate_verdict

    verdict = gate_verdict(
        evidence_status="verified",
        answer_verified=True,
        contradictions=(),
        gaps=(),
        integrity_valid=False,
        delivered=True,
    )
    assert verdict["decision"] == "block"
    assert verdict["summary"] == "the ledger itself does not verify"


def test_gate_warns_rather_than_passing_an_unfinished_run() -> None:
    """`finalized` is not success.

    A measured run finished with ``phase=finalized`` while having changed no
    file and met no obligation.  Reading the phase as "done" is exactly the
    false assurance the product must not produce, so the gate refuses to pass
    it.
    """
    from xenon.report import gate_verdict

    verdict = gate_verdict(
        evidence_status="partial",
        answer_verified=False,
        contradictions=(),
        gaps=({"id": "v2-file_changed-1"}, {"id": "v2-test_passed-2"}),
        integrity_valid=True,
        delivered=True,
    )
    assert verdict["decision"] == "warn"
    assert any("2 obligation" in item for item in verdict["reasons"])


def test_gate_does_not_pass_a_run_that_delivered_nothing() -> None:
    from xenon.report import gate_verdict

    verdict = gate_verdict(
        evidence_status="unverified",
        answer_verified=False,
        contradictions=(),
        gaps=(),
        integrity_valid=True,
        delivered=False,
    )
    assert verdict["decision"] == "warn"
    assert any("no answer" in item for item in verdict["reasons"])


def test_the_report_carries_its_schema_version_and_gate(tmp_path: Path) -> None:
    """A CI gate must be able to refuse a report it does not understand."""
    from xenon.report import SCHEMA_VERSION

    report = build_report(_ledger(tmp_path))

    assert report["schema_version"] == SCHEMA_VERSION
    assert report["gate"]["decision"] in {"pass", "warn", "block"}
    assert isinstance(report["gate"]["reasons"], list)


def test_file_followups_are_scoped_to_the_latest_failure(tmp_path: Path) -> None:
    path = tmp_path / "t.jsonl"
    ledger = Ledger(path, "t")
    ledger.append(EventKind.TASK_STARTED, EventSource.RUNTIME, {"workspace": "C:/repo"})
    for call, status, kind, target, digest in [
        ("1", "failed", "fs_write", r"C:\repo\a", "bad"),
        ("2", "ok", "fs_write", "other/a", "a" * 64),
        ("3", "ok", "fs_write", "a", "b" * 64),
        ("4", "timeout", "fs_delete", "./a", None),
        ("5", "ok", "fs_write", "a", "c" * 64),
    ]:
        effect = {
            "type": kind,
            "paths": [target],
            "hashes": {target: digest},
            "changed": True,
        }
        receipt = {"call_id": call, "status": status, "effects": [effect]}
        ledger.append(EventKind.TOOL_RECEIPT, EventSource.RUNTIME, {"receipt": receipt})
    before = path.read_bytes()
    delivery = build_report(path)["delivery"]
    first, second = delivery["failed_file_effects"]
    assert [(f["call_id"], f["relation"]) for f in first["followups"]] == [
        ("3", "unknown"),
        ("4", "deleted"),
    ]
    assert [f["relation"] for f in second["followups"]] == ["present"]
    assert path.read_bytes() == before


def test_gate_and_replay_follow_close_and_reopen(tmp_path: Path) -> None:
    from xenon.replay import metrics, why

    path = tmp_path / "task.jsonl"
    ledger = Ledger(path, "task")
    ledger.append(EventKind.DELIVERED, EventSource.RUNTIME, {"answer": "done"})

    def record(kind, reason):
        ledger.append(kind, EventSource.GATE, {"obligation_id": "edit", "reason": reason})

    record(EventKind.DEBT_OPENED, "failed")
    assert build_report(path)["gate"]["decision"] == "warn"
    record(EventKind.DEBT_CLOSED, "verified by a later fact")
    report = build_report(path)
    assert report["gaps"] == []
    assert report["gate"]["decision"] == "pass"
    assert not report["status"]["answer_verified"]
    assert not why(ledger.read())["open_debt"]

    record(EventKind.DEBT_OPENED, "new failure")
    record(EventKind.DEBT_OPENED, "still failing")
    report = build_report(path)
    assert [item["reason"] for item in report["gaps"]] == ["still failing"]
    assert report["gate"]["decision"] == "warn"
    assert metrics(ledger.read())["open_debt"] == ["edit"]
    assert why(ledger.read())["open_debt"] == ["still failing"]
    assert [f["text"] for f in why(ledger.read())["facts"] if f["kind"] == "debt_opened"] == [
        "edit: still failing"
    ]


def test_open_delivery_rollback_blocks_independently_of_snapshot(tmp_path: Path) -> None:
    from xenon.report import render_comment

    path = tmp_path / "task.jsonl"
    ledger = Ledger(path, "task")
    start = {"task_id": "task"}
    ledger.append(EventKind.TASK_STARTED, EventSource.RUNTIME, start)
    ledger.append(EventKind.DEBT_OPENED, EventSource.GATE, {"obligation_id": "finalize"})
    rollback = {"obligation_id": "delivery-rollback"}
    ledger.append(EventKind.DEBT_OPENED, EventSource.GATE, rollback)
    original = path.read_bytes()
    snapshot = path.with_suffix(".result.json")
    for data, expected in [
        (None, "absent"),
        ('{"accepted":false}', "consistent"),
        ('{"accepted":true}', "conflict"),
        ("{", "invalid"),
    ]:
        if data is not None:
            snapshot.write_text(data, encoding="utf-8")
        report = build_report(path)
        assert report["integrity"]["snapshot"]["status"] == expected
        assert report["gate"]["decision"] == "block"
        assert "rollback" in report["gate"]["summary"]
        assert "rollback" in report["gate"]["reasons"][0]
        if expected in ("conflict", "invalid"):
            assert any("snapshot" in reason for reason in report["gate"]["reasons"])
        assert not report["contradictions"]
        assert not report["status"]["delivered"]
        assert not report["status"]["answer_verified"]
        assert render_comment(report).startswith("### ❌")
        assert "**Blocked**" in render_markdown(report)
        assert path.read_bytes() == original

    snapshot.unlink()
    ledger.append(EventKind.DEBT_CLOSED, EventSource.GATE, rollback)
    assert build_report(path)["gate"]["decision"] == "warn"
    ledger.append(EventKind.DEBT_OPENED, EventSource.GATE, rollback)
    assert build_report(path)["gate"]["decision"] == "block"
    ledger.append(EventKind.TASK_STARTED, EventSource.RUNTIME, start)
    assert build_report(path)["gate"]["decision"] == "warn"


def _bound_delivery(
    tmp_path: Path, status: str, *, answer: str = "done", before_delivery=None
) -> Path:
    from xenon.kernel.contracts import FsWrite, ReceiptStatus, ToolReceipt

    path = tmp_path / "task.jsonl"
    ledger = Ledger(path, "task")
    ledger.append(EventKind.TASK_STARTED, EventSource.RUNTIME, {"task_id": "task"})
    ledger.append_receipt(ToolReceipt(
        receipt_id="r", call_id="c", task_id="task", tool="edit",
        status=ReceiptStatus.OK, effects=(FsWrite(paths=("a.py",)),),
    ))
    facts = ledger.read(EventKind.TOOL_RECEIPT)[-1].payload["fact_ids"]
    ledger.append(
        EventKind.CLAIM_PROPOSED, EventSource.LLM,
        {"claim_id": "c", "kind": "file_changed", "target": "a.py"},
    )
    ledger.append(
        EventKind.CLAIM_RESOLVED, EventSource.GATE,
        {"claim_id": "c", "status": "bound", "fact_ids": facts},
    )
    if before_delivery:
        ledger.append(*before_delivery)
    ledger.append(EventKind.DELIVERED, EventSource.RUNTIME, {"answer": answer})
    ledger.append(
        EventKind.FINALIZED, EventSource.RUNTIME,
        {"commit": None, "evidence_status": status},
    )
    return path


def test_repeated_claim_id_keeps_each_claim_its_own_binding(tmp_path: Path) -> None:
    from xenon.kernel.contracts import FsWrite, ReceiptStatus, ToolReceipt

    path = tmp_path / "dup.jsonl"
    ledger = Ledger(path, "dup")
    ledger.append(EventKind.TASK_STARTED, EventSource.RUNTIME, {"task_id": "dup"})
    ledger.append_receipt(ToolReceipt(
        receipt_id="r", call_id="c", task_id="dup", tool="edit",
        status=ReceiptStatus.OK, effects=(FsWrite(paths=("calc.py",)),),
    ))
    facts = ledger.read(EventKind.TOOL_RECEIPT)[-1].payload["fact_ids"]
    # The runtime proposes the whole batch first, then resolves it in order.
    for target in ("never.py", "calc.py"):
        ledger.append(
            EventKind.CLAIM_PROPOSED, EventSource.LLM,
            {"claim_id": "c1", "kind": "file_changed", "target": target},
        )
    ledger.append(
        EventKind.CLAIM_RESOLVED, EventSource.GATE,
        {"claim_id": "c1", "status": "unresolved", "fact_ids": []},
    )
    ledger.append(
        EventKind.CLAIM_RESOLVED, EventSource.GATE,
        {"claim_id": "c1", "status": "bound", "fact_ids": facts},
    )
    ledger.append(EventKind.DELIVERED, EventSource.RUNTIME, {"answer": "both"})
    ledger.append(
        EventKind.FINALIZED, EventSource.RUNTIME,
        {"commit": None, "evidence_status": "verified"},
    )

    report = build_report(path)
    rows = [(item["target"], item["status"]) for item in report["claims"]]
    assert rows == [("never.py", "unresolved"), ("calc.py", "bound")], rows
    assert report["gate"]["decision"] == "block"


def _shared_id_run(
    ledger: Ledger, targets: Sequence[str], statuses: Sequence[str]
) -> None:
    """Propose a batch under one claim id, then record resolutions in order."""
    from xenon.kernel.contracts import FsWrite, ReceiptStatus, ToolReceipt

    ledger.append(EventKind.TASK_STARTED, EventSource.RUNTIME, {"task_id": "dup"})
    ledger.append_receipt(ToolReceipt(
        receipt_id="r", call_id="c", task_id="dup", tool="edit",
        status=ReceiptStatus.OK, effects=(FsWrite(paths=("calc.py",)),),
    ))
    facts = ledger.read(EventKind.TOOL_RECEIPT)[-1].payload["fact_ids"]
    for target in targets:
        ledger.append(
            EventKind.CLAIM_PROPOSED, EventSource.LLM,
            {"claim_id": "c1", "kind": "file_changed", "target": target},
        )
    for status in statuses:
        ledger.append(
            EventKind.CLAIM_RESOLVED, EventSource.GATE,
            {"claim_id": "c1", "status": status,
             "fact_ids": facts if status == "bound" else []},
        )
    ledger.append(EventKind.DELIVERED, EventSource.RUNTIME, {"answer": "both"})
    ledger.append(
        EventKind.FINALIZED, EventSource.RUNTIME,
        {"commit": None, "evidence_status": "verified"},
    )


def _shared_id_ledger(
    tmp_path: Path, targets: Sequence[str], statuses: Sequence[str]
) -> Path:
    path = tmp_path / "dup.jsonl"
    _shared_id_run(Ledger(path, "dup"), targets, statuses)
    return path


def test_repeated_claim_id_calc_first_binds_only_calc(tmp_path: Path) -> None:
    path = _shared_id_ledger(
        tmp_path, ["calc.py", "never.py"], ["bound", "unresolved"]
    )
    report = build_report(path)
    rows = [(item["target"], item["status"]) for item in report["claims"]]
    assert rows == [("calc.py", "bound"), ("never.py", "unresolved")], rows
    assert report["claims"][0]["fact_ids"]
    assert not report["claims"][1]["fact_ids"]
    assert report["gate"]["decision"] == "block"


def test_repeated_claim_id_reports_the_ambiguity(tmp_path: Path) -> None:
    path = _shared_id_ledger(
        tmp_path, ["never.py", "calc.py"], ["unresolved", "bound"]
    )
    report = build_report(path)
    assert all("claim id is reused" in item["reason"] for item in report["claims"])
    assert report["gate"]["decision"] == "block"


def test_old_ledger_later_bound_cannot_backfill_missing_evidence(
    tmp_path: Path,
) -> None:
    # Recorded as unresolved, then "bound" for the same proposal.  The first
    # resolution decides the proposal; a later success must not replace it.
    path = _shared_id_ledger(tmp_path, ["calc.py"], ["unresolved", "bound"])
    report = build_report(path)
    rows = [(item["target"], item["status"]) for item in report["claims"]]
    assert rows == [("calc.py", "unresolved")], rows
    assert report["gate"]["decision"] == "block"


def test_extra_later_bound_after_bound_is_a_conflict_not_ignored(
    tmp_path: Path,
) -> None:
    # The reverse order: a proposal is bound first, then a second resolution
    # arrives with no proposal left to pair with.  It must not be dropped
    # silently, and the claim must not stay verified.
    path = _shared_id_ledger(tmp_path, ["calc.py"], ["bound", "unresolved"])
    report = build_report(path)
    rows = [(item["target"], item["status"]) for item in report["claims"]]
    assert rows == [("calc.py", "unresolved")], rows
    assert report["gate"]["decision"] == "block"
    assert report["status"]["answer_verified"] is False


def test_claim_id_reused_across_runs_is_scoped_to_the_latest_run(
    tmp_path: Path,
) -> None:
    path = tmp_path / "multi.jsonl"
    earlier = Ledger(path, "dup")
    earlier.append(EventKind.TASK_STARTED, EventSource.RUNTIME, {"task_id": "dup"})
    earlier.append(
        EventKind.CLAIM_PROPOSED, EventSource.LLM,
        {"claim_id": "c1", "kind": "file_changed", "target": "never.py"},
    )
    earlier.append(
        EventKind.CLAIM_RESOLVED, EventSource.GATE,
        {"claim_id": "c1", "status": "unresolved", "fact_ids": []},
    )
    _shared_id_run(Ledger(path, "dup"), ["calc.py"], ["bound"])
    report = build_report(path)
    rows = [(item["target"], item["status"]) for item in report["claims"]]
    assert rows == [("calc.py", "bound")], rows
    assert "claim id is reused" not in json.dumps(report["claims"])
    assert report["gate"]["decision"] == "pass"


def test_repeated_claim_id_blocks_in_cli_and_mcp_for_both_orders(
    tmp_path: Path,
) -> None:
    from types import SimpleNamespace

    from xenon.main import _cmd_report
    from xenon.mcp.server import McpServer

    for order, statuses in (
        (["never.py", "calc.py"], ["unresolved", "bound"]),
        (["calc.py", "never.py"], ["bound", "unresolved"]),
    ):
        case = tmp_path / "-".join(order)
        case.mkdir()
        path = _shared_id_ledger(case, order, statuses)
        recorded = [
            e.payload["status"]
            for e in Ledger.open(path).read()
            if e.kind == EventKind.CLAIM_RESOLVED
        ]
        assert recorded == statuses
        assert _cmd_report(
            str(path), SimpleNamespace(json=False, out=str(tmp_path / "out"))
        ) == 0
        text = (tmp_path / "out" / f"{path.stem}.report.md").read_text(
            encoding="utf-8"
        )
        assert "never.py" in text
        remote = json.loads(
            McpServer(workspace=str(tmp_path)).dispatch(
                "xenon_evidence", {"ledger": str(path)}
            )
        )
        assert remote["gate"]["decision"] == "block"
        assert build_report(path)["gate"]["decision"] == "block"


def test_snapshot_cannot_promote_partial_delivery(tmp_path: Path) -> None:
    from xenon.mcp.server import McpServer
    from xenon.report import main, render_comment

    path = _bound_delivery(tmp_path, "partial")
    original = path.read_bytes()
    assert main([str(path), "--strict"]) == 1
    cached = dict(evidence_status="verified", answer="injected", finalize_sha="fake",
                  task_id="other", accepted=1, phase="planned")
    path.with_suffix(".result.json").write_text(json.dumps(cached), encoding="utf-8")
    report = build_report(path)
    server = McpServer(workspace=str(tmp_path))
    remote = json.loads(server.dispatch("xenon_evidence", {"ledger": str(path)}))
    assert remote["status"] == report["status"]
    assert remote["integrity"]["snapshot"] == report["integrity"]["snapshot"]
    assert report["integrity"]["valid"]
    assert set(report["integrity"]["snapshot"]["conflicts"]) == set(cached)
    assert report["status"]["evidence_status"] == "partial"
    assert not report["status"]["answer_verified"]
    assert report["status"]["commit"] == ""
    assert report["answer"] == "done"
    assert report["gate"]["decision"] == "block"
    assert "injected" not in json.dumps(report)
    assert "snapshot conflict" in render_comment(report)
    assert "snapshot conflict" in render_markdown(report)
    assert main([str(path), "--strict"]) == 1
    assert path.read_bytes() == original


def test_verified_ledger_with_missing_matching_or_broken_cache(tmp_path: Path) -> None:
    from xenon.report import main

    path = _bound_delivery(tmp_path, "verified")
    snapshot = path.with_suffix(".result.json")
    assert build_report(path)["integrity"]["snapshot"]["status"] == "absent"
    assert main([str(path), "--strict"]) == 0
    snapshot.write_text('{"answer":"done","finalize_sha":""}', encoding="utf-8")
    assert build_report(path)["integrity"]["snapshot"]["status"] == "consistent"
    assert main([str(path), "--strict"]) == 0
    other = tmp_path / "other.json"
    other.write_text('{"answer":"different"}', encoding="utf-8")
    assert not build_report(path, result_path=other)["status"]["answer_verified"]
    for data, status in [('{"answer":"other"}', "conflict"), ("[", "invalid"), ("[]", "invalid")]:
        snapshot.write_text(data, encoding="utf-8")
        report = build_report(path)
        assert report["integrity"]["snapshot"]["status"] == status
        assert report["gate"]["decision"] == "block"
        assert main([str(path), "--strict"]) == 1


@pytest.mark.parametrize("evidence_status", ["partial", "unverified", "verified"])
def test_gate_verdict_unverified_answer_summary(evidence_status: str) -> None:
    from xenon.report import gate_verdict

    verdict = gate_verdict(
        evidence_status=evidence_status,
        answer_verified=False,
        contradictions=[],
        gaps=[],
        integrity_valid=True,
        delivered=True,
    )
    assert verdict == {
        "decision": "pass",
        "reasons": [],
        "summary": "no unmet obligation; the answer is not verified",
    }
    assert "no checkable claim" not in verdict["summary"]

    verified = gate_verdict(
        evidence_status=evidence_status,
        answer_verified=True,
        contradictions=[],
        gaps=[],
        integrity_valid=True,
        delivered=True,
    )
    assert verified == {
        "decision": "pass",
        "reasons": [],
        "summary": "every claim is bound to a receipt and every obligation is met",
    }


@pytest.mark.parametrize("second", ["started", "claimless", "reused_id"])
def test_new_run_cannot_inherit_a_verified_answer(tmp_path, monkeypatch, second):
    from xenon.mcp.server import McpServer
    from xenon.repl import kernel_evidence
    from xenon.report import main

    path = _bound_delivery(tmp_path, "verified")
    ledger = Ledger.open(path)
    ledger.append(
        EventKind.TASK_STARTED, EventSource.RUNTIME,
        {"task_id": "task", "objective": "second run"},
    )
    if second == "reused_id":
        ledger.append(
            EventKind.CLAIM_PROPOSED, EventSource.LLM,
            {"claim_id": "c", "kind": "file_changed", "target": "b.py"},
        )
    if second != "started":
        ledger.append(EventKind.DELIVERED, EventSource.RUNTIME, {"answer": "later"})
        ledger.append(EventKind.FINALIZED, EventSource.RUNTIME, {"evidence_status": "verified"})

    original = path.read_bytes()
    assert main([str(path), "--strict", "--json"]) == 1
    report = build_report(path)
    assert report["task"]["objective"] == "second run"
    assert not report["status"]["answer_verified"]
    assert report["status"]["delivered"] is (second != "started")
    assert report["answer"] == ("" if second == "started" else "later")
    assert report["tools"]["calls"] == 0
    assert report["integrity"]["events"] == len(ledger.read())
    assert report["integrity"]["last_hash"] == ledger.verify().last_hash
    if second == "reused_id":
        assert [claim["status"] for claim in report["claims"]] == ["unresolved"]
    else:
        assert report["claims"] == []
    if second == "started":
        assert report["gate"]["decision"] != "pass"
        assert report["status"]["evidence_status"] == "unverified"

    server = McpServer(workspace=str(tmp_path))
    remote = json.loads(server.dispatch("xenon_evidence", {"ledger": str(path)}))
    assert remote["status"] == report["status"]
    assert remote["gate"] == report["gate"]
    monkeypatch.setattr(kernel_evidence, "kernel_ledger_dir", lambda: tmp_path)
    view = kernel_evidence.load_kernel_evidence(path)
    assert view.result["answer"] == report["answer"]
    assert view.events == ledger.read()
    assert path.read_bytes() == original

    if second == "reused_id":
        # Even a recorded binding cannot borrow the previous run's receipt.
        old = ledger.read(EventKind.TOOL_RECEIPT)[0].payload["fact_ids"]
        ledger.append(EventKind.TASK_STARTED, EventSource.RUNTIME, {"task_id": "task"})
        ledger.append(EventKind.CLAIM_PROPOSED, EventSource.LLM,
                      {"claim_id": "c", "kind": "file_changed", "target": "a.py"})
        ledger.append(EventKind.CLAIM_RESOLVED, EventSource.GATE,
                      {"claim_id": "c", "status": "bound", "fact_ids": old})
        ledger.append(EventKind.DELIVERED, EventSource.RUNTIME, {"answer": "done"})
        ledger.append(EventKind.FINALIZED, EventSource.RUNTIME, {"evidence_status": "verified"})
        stale = build_report(path)
        assert stale["tools"]["calls"] == 0
        assert not stale["status"]["answer_verified"]
        assert stale["gate"]["decision"] == "block"
        assert main([str(path), "--strict"]) == 1


def test_new_run_can_verify_its_own_claim_with_full_chain_integrity(tmp_path):
    from xenon.report import main

    path = tmp_path / "task.jsonl"
    ledger = Ledger(path, "task")
    ledger.append(EventKind.TASK_STARTED, EventSource.RUNTIME, {"objective": "old"})
    ledger.append(EventKind.CLAIM_PROPOSED, EventSource.LLM, {"claim_id": "unfinished"})
    assert _bound_delivery(tmp_path, "verified") == path
    report = build_report(path)
    assert report["status"]["answer_verified"]
    assert main([str(path), "--strict"]) == 0

    # Earlier events are outside the answer scope but still protected by the chain.
    history = path.read_bytes()
    path.write_bytes(history.replace(b'"old"', b'"bad"', 1))
    broken = build_report(path)
    assert not broken["integrity"]["valid"]
    assert not broken["status"]["answer_verified"]
    assert main([str(path), "--strict"]) == 1


def test_build_report_loads_and_verifies_the_parent_once(
    tmp_path: Path, monkeypatch
) -> None:
    """The branch section must reuse the parent snapshot, not reopen it."""

    from xenon.ledger import store

    path = _ledger(tmp_path)
    counts = {"load": 0, "verify": 0}
    real_load = store.Ledger._load
    real_verify = store.Ledger.verify

    def counting_load(self: Ledger) -> None:
        counts["load"] += 1
        real_load(self)

    def counting_verify(self: Ledger, hmac_key: bytes | None = None):
        counts["verify"] += 1
        return real_verify(self, hmac_key=hmac_key)

    monkeypatch.setattr(store.Ledger, "_load", counting_load)
    monkeypatch.setattr(store.Ledger, "verify", counting_verify)
    build_report(path)
    assert counts == {"load": 1, "verify": 1}


def test_second_report_sees_events_appended_after_the_first(tmp_path: Path) -> None:
    """Independent reports must not share a cached parent snapshot."""

    path = _ledger(tmp_path)
    first = build_report(path)
    Ledger.open(path).append(
        EventKind.CLAIM_PROPOSED,
        EventSource.LLM,
        {"claim_id": "late-claim", "kind": "file_changed", "source": "llm"},
    )
    second = build_report(path)
    assert second["integrity"]["events"] == first["integrity"]["events"] + 1
    assert second["integrity"]["valid"]


def test_an_earlier_receipt_does_not_prove_a_later_start(tmp_path):
    path = _bound_delivery(tmp_path, "verified", before_delivery=(
        EventKind.TOOL_STARTED, EventSource.RUNTIME, {"call_id": "c", "tool": "edit"},
    ))
    report = build_report(path)
    assert report["status"]["delivered"]
    assert not report["status"]["answer_verified"]
    assert [call["call_id"] for call in report["unknown_calls"]] == ["c"]
