"""Kernel planned-plan approval is a session decision (#278)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import xenon.kernel  # noqa: F401 — break the ledger/kernel import cycle
from xenon.ledger.events import EventKind, EventSource
from xenon.ledger.store import Ledger
from xenon.repl.command_groups.plan import _cmd_plan
from xenon.repl.kernel_evidence import (
    accepted_plan_digest,
    load_kernel_evidence,
    plan_approval,
    planned_plan,
    restore_session_pointer,
    snapshot_for_session,
)


def _plan_dict() -> dict:
    return {
        "analysis": "inspect then edit",
        "steps": [
            {
                "step_id": 1,
                "kind": "inspect",
                "targets": ["calc/add.py"],
                "depends_on": [],
                "prefer": None,
                "intent": {
                    "capability": "read",
                    "params": {"file_path": "calc/add.py"},
                    "targets": ["calc/add.py"],
                    "prefer": None,
                },
                "expects": [],
            },
            {
                "step_id": 2,
                "kind": "edit",
                "targets": ["calc/add.py"],
                "depends_on": [1],
                "prefer": None,
                "intent": {
                    "capability": "edit",
                    "params": {"files": [{"path": "calc/add.py"}]},
                    "targets": ["calc/add.py"],
                    "prefer": None,
                },
                "expects": [
                    {
                        "id": "edit-1",
                        "kind": "file_changed",
                        "target": "calc/add.py",
                        "expect": {},
                        "since_seq": 0,
                    }
                ],
            },
        ],
    }


def _make_planned_ledger(directory: Path, task_id: str = "planned") -> Path:
    path = directory / f"{task_id}.jsonl"
    ledger = Ledger(path, task_id)
    plan = _plan_dict()
    ledger.append(
        EventKind.TASK_STARTED,
        EventSource.RUNTIME,
        {
            "objective": "inspect then edit",
            "user_objective": "inspect then edit",
            "workspace": str(directory),
        },
    )
    ledger.append(EventKind.PLAN_PROPOSED, EventSource.LLM, {"plan": plan})
    ledger.append(EventKind.PLAN_ACCEPTED, EventSource.RUNTIME, {"plan": plan})
    ledger.append(
        EventKind.STATE_TRANSITION,
        EventSource.RUNTIME,
        {"from": "running", "to": "planned"},
    )
    path.with_suffix(".result.json").write_text(
        json.dumps(
            {
                "task_id": task_id,
                "accepted": False,
                "phase": "planned",
                "answer": "1. inspect\n2. edit",
                "evidence_status": "unverified",
            }
        ),
        encoding="utf-8",
    )
    return path


class ApprovalRepl:
    def __init__(self, path: Path) -> None:
        self._last_kernel_ledger = path
        self._last_kernel_task_id = path.stem
        self._plan_mode_active = True
        self.events: list[dict] = []  # no session events are written anymore


@pytest.fixture()
def planned(tmp_path: Path, monkeypatch) -> tuple[Path, ApprovalRepl]:
    import xenon.repl.kernel_evidence as module

    monkeypatch.setattr(module, "kernel_ledger_dir", lambda: tmp_path)
    path = _make_planned_ledger(tmp_path)
    return path, ApprovalRepl(path)


def test_planned_plan_parses_intents_and_expectations(planned) -> None:
    path, _repl = planned
    evidence = load_kernel_evidence(path)
    assert evidence is not None
    extracted = planned_plan(evidence)
    assert extracted is not None
    assert extracted.task_id == "planned"
    assert [step.id for step in extracted.plan.steps] == [1, 2]
    assert extracted.plan.steps[0].intent.capability.value == "read"
    assert extracted.plan.steps[1].depends_on == (1,)
    assert extracted.plan.steps[1].expects[0].id == "edit-1"
    assert len(extracted.digest) == 64
    assert plan_approval(path, "planned") is None


def test_plan_approve_records_binding_and_exits_plan_mode(planned) -> None:
    path, repl = planned
    before = len(Ledger(path, "planned").read())

    out = _cmd_plan(args="approve", session_state={"_repl": repl})

    assert "已批准并绑定" in out
    assert repl._plan_mode_active is False
    # The decision is a ledger fact now, not a session-event write.
    assert repl.events == []
    assert len(Ledger(path, "planned").read()) == before + 1
    decision = plan_approval(path, "planned")
    assert decision is not None
    assert decision["status"] == "approved"
    assert len(decision["plan_digest"]) == 64
    assert decision["event_id"]  # approval_id is a fresh 12-char id

    again = _cmd_plan(args="approve", session_state={"_repl": repl})
    assert "无需重复审批" in again
    assert len(Ledger(path, "planned").read()) == before + 1


def test_plan_approve_executes_through_resume_kernel_plan(
    planned, monkeypatch
) -> None:
    _path, repl = planned
    repl.registry = SimpleNamespace(get_role_priority=lambda _role: ["test/fake"])
    repl._make_callback = lambda: object()
    calls: list[dict] = []

    def _resume(repl_arg, **kwargs):
        calls.append(kwargs)
        return SimpleNamespace(
            result=SimpleNamespace(
                phase=SimpleNamespace(value="finalized"),
                accepted=True,
                finalize_sha="abc1234",
            )
        )

    monkeypatch.setattr(
        "xenon.repl.runtime_adapter.resume_kernel_plan", _resume
    )

    out = _cmd_plan(args="approve", session_state={"_repl": repl})

    assert "计划已批准并执行" in out
    assert "finalized" in out
    assert calls[0]["task_id"] == "planned"
    assert len(calls[0]["approval_id"]) == 12  # uuid.uuid4().hex[:12]
    assert len(calls[0]["plan_digest"]) == 64


def test_plan_approve_reports_execution_start_failure(planned, monkeypatch) -> None:
    _path, repl = planned
    repl.registry = SimpleNamespace(get_role_priority=lambda _role: ["test/fake"])
    repl._make_callback = lambda: object()

    def _boom(*args, **kwargs):
        raise RuntimeError("resume failed")

    monkeypatch.setattr(
        "xenon.repl.runtime_adapter.resume_kernel_plan", _boom
    )

    out = _cmd_plan(args="approve", session_state={"_repl": repl})

    assert "执行启动失败" in out
    assert "resume failed" in out
    assert plan_approval(_path, "planned")["status"] == "approved"

    # A second start can fail before either the runtime or the fallback writes.
    _make_planned_ledger(_path.parent)
    repl._plan_mode_active = True
    monkeypatch.setattr("xenon.repl.command_groups.plan._record_plan_decision",
                        lambda *args: False)
    out = _cmd_plan(args="approve", session_state={"_repl": repl})
    assert "无法确认" in out and "审批已记录，但" not in out
    assert repl._plan_mode_active and plan_approval(_path, "planned") is None


def test_snapshot_persists_the_plan_approval(planned) -> None:
    path, repl = planned
    _cmd_plan(args="approve", session_state={"_repl": repl})

    snapshot = snapshot_for_session(repl)

    assert snapshot is not None
    assert snapshot["task_id"] == "planned"
    approval = snapshot["approval"]
    assert approval["status"] == "approved"
    decision = plan_approval(path, "planned")
    assert decision is not None
    assert approval["plan_digest"] == decision["plan_digest"]
    assert path.exists()


def test_resume_restores_approved_state(planned) -> None:
    _path, repl = planned
    _cmd_plan(args="approve", session_state={"_repl": repl})
    snapshot = snapshot_for_session(repl)

    restored = ApprovalRepl(_path)
    restored.events = []
    assert restore_session_pointer(
        restored, {"kernel_evidence": snapshot}
    )
    out = _cmd_plan(args="status", session_state={"_repl": restored})

    assert "计划已批准" in out
    assert "待确认" not in out


def test_resume_ignores_approval_for_a_different_plan_digest(planned) -> None:
    """A snapshot approval for a different plan revision never grants authority.

    The decision is authoritative in the ledger, so the snapshot fallback is
    only consulted when the ledger has no decision — and then it must still
    match the ledger's accepted-plan digest.
    """

    path, repl = planned
    snapshot = snapshot_for_session(repl)
    assert snapshot is not None
    snapshot["approval"] = {
        "task_id": "planned",
        "status": "approved",
        "plan_digest": "0" * 64,
    }

    restored = ApprovalRepl(path)
    assert restore_session_pointer(
        restored, {"kernel_evidence": snapshot}
    )
    out = _cmd_plan(args="status", session_state={"_repl": restored})

    assert "待确认" in out
    assert "计划已批准" not in out


def test_resume_without_approval_stays_pending(planned) -> None:
    _path, repl = planned
    snapshot = snapshot_for_session(repl)
    assert snapshot is not None
    assert "approval" not in snapshot

    restored = ApprovalRepl(_path)
    restored.events = []
    assert restore_session_pointer(
        restored, {"kernel_evidence": snapshot}
    )
    out = _cmd_plan(args="status", session_state={"_repl": restored})

    assert "待确认" in out


def test_resume_ignores_approval_for_another_task(planned) -> None:
    """A snapshot approval for another task never leaks into this one."""

    path, repl = planned
    snapshot = snapshot_for_session(repl)
    assert snapshot is not None
    snapshot["approval"] = {
        "task_id": "someone-else",
        "status": "approved",
        "plan_digest": "0" * 64,
    }

    restored = ApprovalRepl(path)
    assert restore_session_pointer(
        restored, {"kernel_evidence": snapshot}
    )
    out = _cmd_plan(args="status", session_state={"_repl": restored})

    assert "待确认" in out


def test_plan_reject_keeps_plan_mode(planned) -> None:
    _path, repl = planned

    out = _cmd_plan(args="reject", session_state={"_repl": repl})

    assert "已驳回" in out
    assert repl._plan_mode_active is True
    assert repl.events == []
    assert plan_approval(_path, "planned")["status"] == "rejected"
    _make_planned_ledger(_path.parent)
    _cmd_plan(args="approve", session_state={"_repl": repl})
    assert plan_approval(_path, "planned")["status"] == "approved"


def test_plan_status_shows_pending_and_approved(planned) -> None:
    _path, repl = planned

    assert "计划待确认" in _cmd_plan(
        args="status", session_state={"_repl": repl}
    )

    _cmd_plan(args="approve", session_state={"_repl": repl})
    status = _cmd_plan(args="status", session_state={"_repl": repl})
    assert "计划已批准（尚未执行）" in status


def test_plan_approve_fails_closed_when_ledger_is_not_planned(
    planned,
) -> None:
    path, repl = planned
    result = json.loads(path.with_suffix(".result.json").read_text("utf-8"))
    result["phase"] = "finalized"
    path.with_suffix(".result.json").write_text(
        json.dumps(result), encoding="utf-8"
    )

    out = _cmd_plan(args="approve", session_state={"_repl": repl})

    assert "不是待确认计划" in out
    assert repl.events == []


def test_plan_approve_fails_closed_when_chain_is_tampered(planned) -> None:
    path, repl = planned
    lines = path.read_text(encoding="utf-8").splitlines()
    payload = json.loads(lines[0])
    payload["payload"]["objective"] = "tampered"
    lines[0] = json.dumps(payload, ensure_ascii=False)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    out = _cmd_plan(args="approve", session_state={"_repl": repl})

    assert "链无效" in out
    assert repl.events == []


def test_plan_approval_reads_the_ledger_without_fallback(planned) -> None:
    """The decision is authoritative from the ledger, not the session events."""

    path, _repl = planned
    digest = accepted_plan_digest(load_kernel_evidence(path))
    Ledger(path, "planned").append(
        EventKind.PLAN_APPROVED,
        EventSource.USER,
        {"approved": True, "approval_id": "evt-1", "plan_digest": digest},
    )

    decision = plan_approval(path, "planned")

    assert decision is not None
    assert decision["status"] == "approved"
    assert decision["plan_digest"] == digest
    assert decision["event_id"] == "evt-1"
    log = Ledger.open(path)
    revised = {**_plan_dict(), "analysis": "revised"}
    log.append(EventKind.PLAN_ACCEPTED, EventSource.RUNTIME, {"plan": revised})
    assert plan_approval(path, "planned") is None
    assert "计划待确认" in _cmd_plan(args="status", session_state={"_repl": _repl})
    _cmd_plan(args="approve", session_state={"_repl": _repl})
    assert plan_approval(path, "planned")["plan_digest"] != digest


def test_plan_reject_writes_plan_rejected_to_the_ledger(planned) -> None:
    """`/plan reject` appends PLAN_REJECTED; the reader sees it with no fallback."""

    path, repl = planned

    out = _cmd_plan(args="reject", session_state={"_repl": repl})

    assert "已驳回" in out
    kinds = [event.kind for event in Ledger(path, "planned").read()]
    assert EventKind.PLAN_REJECTED in kinds
    assert EventKind.PLAN_APPROVED not in kinds
    decision = plan_approval(path, "planned")
    assert decision is not None
    assert decision["status"] == "rejected"
