"""Kernel ledger views for /evidence and /resume (#236)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from xenon.kernel.contracts import (
    FsWrite,
    ReceiptStatus,
    TestRun,
    ToolReceipt,
)
from xenon.ledger.events import (
    EventKind,
    EventSource,
    receipt_event_payload,
)
from xenon.ledger.store import Ledger
from xenon.repl.command_groups.evidence import _cmd_evidence
from xenon.repl.kernel_evidence import (
    load_kernel_evidence,
    render_kernel_evidence,
    restore_session_pointer,
    resume_prompt_for_kernel,
    snapshot_for_session,
)


def _make_ledger(directory: Path, task_id: str = "kernel-1") -> Path:
    path = directory / f"{task_id}.jsonl"
    ledger = Ledger(path, task_id)
    ledger.append(
        EventKind.TASK_STARTED,
        EventSource.RUNTIME,
        {"objective": "fix add", "workspace": str(directory)},
    )
    receipt = ToolReceipt(
        receipt_id="r-write",
        call_id="c-write",
        task_id=task_id,
        tool="apply_patch",
        status=ReceiptStatus.OK,
        effects=(
            FsWrite(paths=("calc/add.py",), hashes={"calc/add.py": "h"}),
            TestRun(
                target="tests/test_add.py",
                tests_run=1,
                passed=1,
                exit_code=0,
            ),
        ),
    )
    ledger.append(
        EventKind.TOOL_RECEIPT,
        EventSource.TOOL,
        receipt_event_payload(receipt),
    )
    ledger.append(
        EventKind.CLAIM_PROPOSED,
        EventSource.LLM,
        {"claim_id": "c1", "kind": "file_changed", "target": "calc/add.py"},
    )
    ledger.append(
        EventKind.CLAIM_RESOLVED,
        EventSource.GATE,
        {"claim_id": "c1", "status": "bound", "fact_ids": ["f1"]},
    )
    ledger.append(
        EventKind.DELIVERED,
        EventSource.RUNTIME,
        {"answer": "fixed add()", "claims": []},
    )
    ledger.append(
        EventKind.FINALIZED,
        EventSource.RUNTIME,
        {"commit": "abc1234", "evidence_status": "verified"},
    )
    path.with_suffix(".result.json").write_text(
        json.dumps(
            {
                "task_id": task_id,
                "accepted": True,
                "phase": "finalized",
                "evidence_status": "verified",
                "finalize_sha": "abc1234",
            }
        ),
        encoding="utf-8",
    )
    return path


def _make_interrupted_ledger(
    directory: Path, task_id: str = "kernel-cancel"
) -> Path:
    """A cancelled kernel ledger: INTERRUPT marks it resumable (A3)."""

    path = directory / f"{task_id}.jsonl"
    ledger = Ledger(path, task_id)
    ledger.append(
        EventKind.TASK_STARTED,
        EventSource.RUNTIME,
        {
            "objective": "fix add",
            "user_objective": "fix add",
            "workspace": str(directory),
        },
    )
    ledger.append(
        EventKind.STATE_TRANSITION,
        EventSource.RUNTIME,
        {"from": "running", "to": "aborted", "reason": "cancelled"},
    )
    ledger.append(
        EventKind.INTERRUPT,
        EventSource.RUNTIME,
        {"reason": "cancelled", "resumable": True},
    )
    return path


def test_resume_prompt_for_kernel_resumable(tmp_path: Path, monkeypatch) -> None:
    import xenon.repl.kernel_evidence as module

    monkeypatch.setattr(module, "kernel_ledger_dir", lambda: tmp_path)
    evidence = load_kernel_evidence(_make_interrupted_ledger(tmp_path))
    assert evidence is not None
    prompt = resume_prompt_for_kernel(evidence)
    assert prompt is not None
    assert "用户取消" in prompt


def test_resume_prompt_for_kernel_not_resumable(
    tmp_path: Path, monkeypatch
) -> None:
    import xenon.repl.kernel_evidence as module

    monkeypatch.setattr(module, "kernel_ledger_dir", lambda: tmp_path)
    # A normally-finalized ledger has no INTERRUPT, so it is not resumable.
    evidence = load_kernel_evidence(_make_ledger(tmp_path, "kernel-done"))
    assert evidence is not None
    assert resume_prompt_for_kernel(evidence) is None


def test_bare_continuation_resumes_a_cancelled_kernel_turn(
    tmp_path: Path, monkeypatch
) -> None:
    """裸「继续」认 kernel 账本的 INTERRUPT 标记，不再依赖树尾节点。"""

    import xenon.repl.kernel_evidence as module
    from xenon.repl.model_registry import ModelRegistry
    from xenon.repl.repl import REPL

    monkeypatch.setattr(module, "kernel_ledger_dir", lambda: tmp_path)
    monkeypatch.setenv("XENON_SESSION_EVENTS_DIR", str(tmp_path))
    path = _make_interrupted_ledger(tmp_path)

    registry = ModelRegistry()
    registry.add_model("openai/test", "test")
    repl = REPL(registry=registry, streaming=False)
    repl._turn_tree_rebuilt = True
    repl._last_kernel_ledger = path

    notice, resumed = repl._resolve_bare_continuation("继续")
    assert notice is None
    assert "续接上一轮任务" in resumed
    assert "用户取消" in resumed


def test_kernel_evidence_human_and_raw_views(
    tmp_path: Path, monkeypatch
) -> None:
    import xenon.repl.kernel_evidence as module

    monkeypatch.setattr(module, "kernel_ledger_dir", lambda: tmp_path)
    path = _make_ledger(tmp_path)
    evidence = load_kernel_evidence(path)
    assert evidence is not None
    assert evidence.integrity.valid
    human = render_kernel_evidence(evidence)
    assert "Kernel evidence" in human
    assert "fix add" in human
    assert "测试" in human
    assert "abc1234" in human
    assert "链: ✅" in human

    raw = render_kernel_evidence(evidence, raw=True)
    assert "raw" in raw
    assert "tool_receipt" in raw
    assert "h=" in raw

    from dataclasses import replace

    from xenon.repl.kernel_evidence import goal_lines

    rows = [{"obligation_id": f"item-{n}", "reason": "x" * 91} for n in range(6)]
    pending = replace(evidence, task_state={**evidence.task_state, "debt": rows},
                      evidence={**evidence.evidence, "debt": rows})
    for view in (render_kernel_evidence(pending), "\n".join(goal_lines(pending))):
        assert "6（仅显示前 5 项）" in view
        assert "item-4" in view and "item-5" not in view and "x" * 90 + "…" in view


def test_kernel_evidence_rejects_tampering(
    tmp_path: Path, monkeypatch
) -> None:
    import xenon.repl.kernel_evidence as module

    monkeypatch.setattr(module, "kernel_ledger_dir", lambda: tmp_path)
    path = _make_ledger(tmp_path, "kernel-tamper")
    lines = path.read_text(encoding="utf-8").splitlines()
    record = json.loads(lines[0])
    record["payload"]["objective"] = "tampered"
    lines[0] = json.dumps(record, ensure_ascii=False)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    evidence = load_kernel_evidence(path)
    assert evidence is not None
    assert evidence.integrity.valid is False
    assert "链: ❌" in render_kernel_evidence(evidence)


def test_evidence_command_prefers_kernel_pointer(
    tmp_path: Path, monkeypatch
) -> None:
    import xenon.repl.kernel_evidence as module

    monkeypatch.setattr(module, "kernel_ledger_dir", lambda: tmp_path)
    path = _make_ledger(tmp_path, "kernel-cmd")
    repl = SimpleNamespace(_last_kernel_ledger=path)
    out = _cmd_evidence(args="", session_state={"_repl": repl})
    assert "Kernel evidence" in out
    assert "kernel-cmd" in out
    assert "fix add" in out

    raw = _cmd_evidence(args="kernel raw", session_state={"_repl": repl})
    assert "Kernel evidence（raw）" in raw
    assert "tool_receipt" in raw

    named = _cmd_evidence(args="kernel-cmd", session_state={"_repl": repl})
    assert "Kernel evidence" in named


def test_task_state_block_uses_kernel_active_goal(
    tmp_path: Path, monkeypatch
) -> None:
    """跨轮次「当前目标」来自会话级账本投影，而非 legacy 树。"""

    import xenon.repl.kernel_evidence as module
    from xenon.repl.turn_flow import TurnFlowMixin

    monkeypatch.setattr(module, "kernel_ledger_dir", lambda: tmp_path)
    path = _make_ledger(tmp_path, "kernel-goal")

    repl = SimpleNamespace(
        _last_kernel_ledger=path,
        _pending_action=None,
        _plan_mode_active=False,
        _session_id="",
        _workspace_root=lambda: tmp_path,
    )
    block = TurnFlowMixin._task_state_block(repl)
    assert "当前目标" in block
    assert "fix add" in block


def test_kernel_pointer_snapshot_and_restore(tmp_path: Path, monkeypatch) -> None:
    import xenon.repl.kernel_evidence as module

    monkeypatch.setattr(module, "kernel_ledger_dir", lambda: tmp_path)
    path = _make_ledger(tmp_path, "kernel-pointer")
    repl = SimpleNamespace(_last_kernel_ledger=path)
    pointer = snapshot_for_session(repl)
    assert pointer is not None
    assert pointer["task_id"] == "kernel-pointer"

    restored = SimpleNamespace(_last_kernel_ledger=None)
    assert restore_session_pointer(restored, {"kernel_evidence": pointer})
    assert restored._last_kernel_ledger == path
    assert restored._last_kernel_task_id == "kernel-pointer"

    outside = tmp_path.parent / "outside.jsonl"
    outside.write_text("{}", encoding="utf-8")
    assert not restore_session_pointer(
        restored, {"kernel_evidence": {"ledger": str(outside)}}
    )
    assert restored._last_kernel_ledger is None


def test_auto_save_persists_kernel_pointer(tmp_path: Path, monkeypatch) -> None:
    import xenon.repl.kernel_evidence as module
    from xenon.repl import session as session_mod
    from xenon.repl.model_registry import ModelRegistry
    from xenon.repl.repl import REPL

    monkeypatch.setattr(module, "kernel_ledger_dir", lambda: tmp_path)
    monkeypatch.setattr(session_mod, "SESSIONS_DIR", tmp_path / "sessions")
    path = _make_ledger(tmp_path, "kernel-auto")
    registry = ModelRegistry()
    registry.add_model("openai/test", "test")
    repl = REPL(registry=registry, streaming=False)
    repl._last_kernel_ledger = path
    repl._auto_save_session(cleanup=False)

    data = session_mod.load_session("_auto")
    pointer = data["extra"]["kernel_evidence"]
    assert pointer["task_id"] == "kernel-auto"
    assert pointer["ledger"] == str(path)


def test_save_and_load_preserve_kernel_pointer(
    tmp_path: Path, monkeypatch
) -> None:
    import xenon.repl.kernel_evidence as module
    from xenon.repl import session as session_mod
    from xenon.repl.command_groups import session as command_session
    from xenon.repl.command_groups.session import _cmd_load, _cmd_resume, _cmd_save
    from xenon.repl.model_registry import ModelRegistry
    from xenon.repl.repl import REPL

    monkeypatch.setattr(module, "kernel_ledger_dir", lambda: tmp_path)
    monkeypatch.setattr(session_mod, "SESSIONS_DIR", tmp_path / "sessions")
    monkeypatch.setattr(command_session, "confirm_action", lambda *a, **k: True)
    path = _make_ledger(tmp_path, "kernel-saved")

    registry = ModelRegistry()
    registry.add_model("openai/test", "test")
    repl = REPL(registry=registry, streaming=False)
    repl._last_kernel_ledger = path
    session_state = {"_repl": repl, "agent_context": repl.agent_context}
    result = _cmd_save(
        args="kernel-save",
        ctx_mgr=repl.ctx_mgr,
        registry=registry,
        session_state=session_state,
    )
    assert "已保存" in result
    data = session_mod.load_session("kernel-save")
    assert data["extra"]["kernel_evidence"]["task_id"] == "kernel-saved"

    restored = REPL(registry=registry, streaming=False)
    assert restored._last_kernel_ledger is None
    _cmd_load(
        args="kernel-save",
        ctx_mgr=restored.ctx_mgr,
        registry=registry,
        session_state={"_repl": restored, "agent_context": restored.agent_context},
    )
    assert restored._last_kernel_ledger == path
    assert restored._last_kernel_task_id == "kernel-saved"

    resumed = REPL(registry=registry, streaming=False)
    _cmd_resume(args="kernel-save", session_state={"_repl": resumed})
    assert resumed._last_kernel_ledger == path


def test_plan_mode_round_trips_through_the_session_snapshot(
    tmp_path: Path, monkeypatch
) -> None:
    """计划模式是 REPL 会话状态，经 /save→/load 快照往返（A4）。"""

    from xenon.repl import session as session_mod
    from xenon.repl.command_groups.session import _cmd_load, _cmd_save
    from xenon.repl.model_registry import ModelRegistry
    from xenon.repl.repl import REPL

    monkeypatch.setattr(session_mod, "SESSIONS_DIR", tmp_path / "sessions")
    registry = ModelRegistry()
    registry.add_model("openai/test", "test")
    repl = REPL(registry=registry, streaming=False)
    repl._plan_mode_active = True

    result = _cmd_save(
        args="plan-mode-save",
        ctx_mgr=repl.ctx_mgr,
        registry=registry,
        session_state={"_repl": repl, "agent_context": repl.agent_context},
    )
    assert "已保存" in result
    data = session_mod.load_session("plan-mode-save")
    assert data["extra"]["plan_mode"] is True

    restored = REPL(registry=registry, streaming=False)
    restored._plan_mode_active = False
    _cmd_load(
        args="plan-mode-save",
        ctx_mgr=restored.ctx_mgr,
        registry=registry,
        session_state={"_repl": restored, "agent_context": restored.agent_context},
    )
    assert restored._plan_mode_active is True


def test_evidence_human_shows_v2_coverage(tmp_path: Path, monkeypatch) -> None:
    import xenon.repl.kernel_evidence as module
    from xenon.ledger.events import EventSource

    monkeypatch.setattr(module, "kernel_ledger_dir", lambda: tmp_path)
    path = _make_ledger(tmp_path, "kernel-audit")
    ledger = Ledger(path, "kernel-audit")
    ledger.append(
        EventKind.AUDIT_REPORTED,
        EventSource.GATE,
        {
            "scope": "final",
            "coverage": [
                {
                    "obligation_id": "mul-created",
                    "kind": "file_created",
                    "target": "calc/mul.py",
                    "status": "unresolved",
                    "reason": "no created file fact",
                    "next_action": "create calc/mul.py",
                }
            ],
            "gaps": [
                {
                    "obligation_id": "mul-created",
                    "reason": "no fact",
                    "next_action": "create calc/mul.py",
                }
            ],
        },
    )
    evidence = load_kernel_evidence(path)
    assert evidence is not None
    rendered = render_kernel_evidence(evidence)
    assert "V2 覆盖" in rendered
    assert "mul-created" in rendered
    assert "create calc/mul.py" in rendered
    assert "审计时缺口" in rendered
    assert "未满足证据" not in rendered
    ledger.append(EventKind.AUDIT_REPORTED, EventSource.GATE,
                  {"scope": "preflight", "coverage": []})
    current = load_kernel_evidence(path)
    assert current is not None
    assert "mul-created" not in render_kernel_evidence(current)
    assert len(current.evidence["audit"]) == 2
