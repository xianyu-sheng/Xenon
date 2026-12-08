"""Plan-mode slash command.

Plan mode is **soft guidance**: while active, requests get a planning
instruction and write/execute contracts are converted into pending approval
gates instead of running.  It never replaces the workspace/approval policy —
those stay independent.

Kernel plan approval is a REPL decision over an immutable ``planned`` ledger.
The decision is written to the ledger (``PLAN_APPROVED`` / ``PLAN_REJECTED``);
the ledger is never rewritten.
"""

from __future__ import annotations

import uuid
from typing import Any

from xenon.repl.command_registry import command_handler, register_command

register_command(
    "/plan",
    "切换计划模式；审批 kernel 待确认计划",
    "/plan [on|off|status|approve|reject]",
)


@command_handler("/plan")
def _cmd_plan(*, args: str, session_state: dict, **kwargs: Any) -> str:
    repl = session_state.get("_repl")
    if repl is None:
        return "❌ /plan 需要交互会话"

    arg = args.strip().lower()
    if arg in {"on", "开启", "打开"}:
        repl._plan_mode_active = True
    elif arg in {"off", "关闭", "退出"}:
        repl._plan_mode_active = False
    elif arg in {"approve", "批准", "通过"}:
        return _decide_plan(repl, approve=True)
    elif arg in {"reject", "驳回", "拒绝"}:
        return _decide_plan(repl, approve=False)
    elif arg in {"", "status", "状态"}:
        return _plan_status(repl)
    else:
        return "用法: /plan [on|off|status|approve|reject]"

    state = "开启" if repl._plan_mode_active else "关闭"
    return f"✅ 计划模式已{state}"


def _plan_status(repl: Any) -> str:
    from xenon.repl.kernel_evidence import (
        current_kernel_evidence,
        plan_lines,
        planned_plan,
        resolve_plan_approval,
    )

    state = "开启" if repl._plan_mode_active else "关闭"
    lines = [f"📋 计划模式：{state}（/plan on|off 切换）"]
    pointer = getattr(repl, "_last_kernel_ledger", None)
    evidence = current_kernel_evidence(repl)
    if evidence is not None:
        lines.append("")
        lines.extend(plan_lines(evidence))
        if not evidence.integrity.valid:
            lines.append("⚠️ 链无效：以上计划仅供取证，不可作为可信交付。")
            return "\n".join(lines)
        extracted = planned_plan(evidence)
        decision = resolve_plan_approval(repl, evidence)
        phase = str(
            (evidence.result or {}).get("phase")
            or evidence.task_state.get("phase")
            or "—"
        )
        finalized = evidence.task_state.get("finalized")
        commit = "-"
        if isinstance(finalized, dict):
            commit = str(finalized.get("commit") or "-")
        if extracted is not None:
            if decision is None:
                lines.append("⏸ 计划待确认：/plan approve 或 /plan reject")
            elif decision["status"] == "approved":
                lines.append("✅ 计划已批准（尚未执行）")
            else:
                lines.append("❌ 计划已驳回（未执行）")
        elif decision is not None:
            if decision["status"] == "rejected":
                lines.append("❌ 计划已驳回（未执行）")
            elif phase in {"finalized", "delivered"}:
                lines.append(
                    f"✅ 计划已批准并执行（phase={phase} · "
                    f"commit={commit[:12]}）"
                )
            elif phase in {"failed", "blocked", "aborted"}:
                lines.append(
                    f"❌ 计划已批准，但执行未交付（phase={phase}）"
                )
            else:
                lines.append(f"⏳ 计划已批准，执行未结束（phase={phase}）")
    elif pointer:
        lines.append("")
        lines.append(
            "⚠️ 当前 kernel ledger 不可读；不退回 legacy 目标投影。"
        )
    return "\n".join(lines)


def _record_plan_rejection(ledger_path: Any, task_id: str, plan_digest: str) -> bool:
    """Append the reject decision to the kernel ledger (symmetric with approve)."""

    from xenon.ledger.events import EventKind, EventSource
    from xenon.ledger.store import Ledger

    try:
        Ledger(ledger_path, task_id).append(
            EventKind.PLAN_REJECTED,
            EventSource.USER,
            {"approved": False, "plan_digest": plan_digest},
        )
        return True
    except Exception:  # noqa: BLE001 — a failed write is reported by the caller
        return False


def _record_plan_approval(
    ledger_path: Any, task_id: str, plan_digest: str, approval_id: str
) -> bool:
    """Append the approve decision to the kernel ledger.

    The decision is the authority: it must survive even when execution cannot
    start (no callback/backend, or a resume that fails).  The write is
    idempotent so a resume that already recorded the fact never doubles it.
    """

    from xenon.ledger.events import EventKind, EventSource
    from xenon.ledger.store import Ledger

    try:
        ledger = Ledger(ledger_path, task_id)
        for event in ledger.read():
            if event.kind in (EventKind.PLAN_APPROVED, EventKind.PLAN_REJECTED):
                return True  # already decided; never re-write the fact
        ledger.append(
            EventKind.PLAN_APPROVED,
            EventSource.USER,
            {
                "approved": True,
                "approval_id": approval_id,
                "plan_digest": plan_digest,
            },
        )
        return True
    except Exception:  # noqa: BLE001 — a failed write is reported by the caller
        return False


def _decide_plan(repl: Any, *, approve: bool) -> str:
    from xenon.repl.kernel_evidence import (
        current_kernel_evidence,
        planned_plan,
        resolve_plan_approval,
    )

    evidence = current_kernel_evidence(repl)
    if evidence is None:
        pointer = getattr(repl, "_last_kernel_ledger", None)
        if pointer:
            return "❌ 当前 kernel ledger 不可读；审批被拒绝。"
        return "❌ 当前没有可审批的 kernel 计划。"
    extracted = planned_plan(evidence)
    if extracted is None:
        if not evidence.integrity.valid:
            return "❌ kernel ledger 链无效；审批被拒绝。"
        phase = str((evidence.result or {}).get("phase") or "")
        return f"❌ 当前 kernel ledger 不是待确认计划（phase={phase or '未知'}）。"

    decision = resolve_plan_approval(repl, evidence)
    if decision is not None:
        if decision["status"] == "approved":
            return "✅ 该计划已批准并绑定；无需重复审批。"
        return "❌ 该计划已驳回；如需重来请重新生成计划。"

    if approve:
        repl._plan_mode_active = False
        approval_id = uuid.uuid4().hex[:12]
        approved_text = (
            "✅ 计划已批准并绑定（尚未执行）。" + chr(10) +
            f"   task: {evidence.task_id} · steps: {len(extracted.plan.steps)}"
        )
        make_callback = getattr(repl, "_make_callback", None)
        registry = getattr(repl, "registry", None)
        if not callable(make_callback) or registry is None:
            if not _record_plan_approval(
                evidence.ledger_path, evidence.task_id, extracted.digest, approval_id
            ):
                return "❌ 批准事实写入账本失败；审批被拒绝。"
            return approved_text
        from xenon.repl.runtime_adapter import resume_kernel_plan

        state = evidence.task_state
        objective = str(state.get("objective") or "")
        user_objective = str(
            state.get("user_objective") or state.get("objective") or ""
        )
        try:
            run = resume_kernel_plan(
                repl,
                task_id=evidence.task_id,
                plan=extracted.plan,
                plan_digest=extracted.digest,
                approval_id=approval_id,
                objective=objective,
                user_objective=user_objective,
            )
        except Exception as exc:  # noqa: BLE001 — approval command must report
            # The human decision must survive a start that never reached the
            # kernel; a resume that already recorded it is left untouched.
            _record_plan_approval(
                evidence.ledger_path, evidence.task_id, extracted.digest, approval_id
            )
            return (
                "✅ 审批已记录，但计划执行启动失败：" + chr(10) +
                f"   {str(exc)[:300]}"
            )
        if run is None:
            _record_plan_approval(
                evidence.ledger_path, evidence.task_id, extracted.digest, approval_id
            )
            return "✅ 审批已记录，但计划执行失败；未标记为已交付。"
        return (
            "✅ 计划已批准并执行。" + chr(10) +
            f"   phase: {run.result.phase.value} · "
            f"accepted: {run.result.accepted} · "
            f"commit: {(run.result.finalize_sha or '-')[:12]}"
        )
    if not _record_plan_rejection(
        evidence.ledger_path, evidence.task_id, extracted.digest
    ):
        return "❌ 驳回事实写入账本失败；审批被拒绝。"
    mode_state = "保持开启" if repl._plan_mode_active else "保持关闭"
    return f"❌ 计划已驳回；未执行，计划模式{mode_state}。"
