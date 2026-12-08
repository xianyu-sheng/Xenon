"""/goal: show the projected goal, pending gate and known artifacts."""

from __future__ import annotations

from typing import Any

from xenon.repl.command_registry import command_handler, register_command

register_command("/goal", "查看当前目标与待批动作（投影视图）", "/goal")


@command_handler("/goal")
def _cmd_goal(*, session_state: dict, **kwargs: Any) -> str:
    repl = session_state.get("_repl")
    if repl is None:
        return "❌ /goal 需要交互会话"

    from xenon.repl.kernel_evidence import current_kernel_evidence, goal_lines

    pointer = getattr(repl, "_last_kernel_ledger", None)
    evidence = current_kernel_evidence(repl)
    if evidence is not None:
        lines = goal_lines(evidence)
        pending = getattr(repl, "_pending_action", None)
        if pending is not None:
            lines.append(f"⏸ 待确认动作：{pending.reason}")
        return "\n".join(lines)
    if pointer:
        return (
            "⚠️ 当前 kernel ledger 不可读（已删除、移出根目录或损坏）；"
            "不退回 legacy 目标投影。"
        )
    return "（当前会话没有可读的 kernel ledger；kernel 回合后可用 /goal）"
