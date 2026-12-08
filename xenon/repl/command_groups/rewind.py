"""/rewind / /fork: 会话回退与分叉（上下文截断 + 新会话 id）。"""

from __future__ import annotations

from typing import Any

from xenon.repl.command_registry import command_handler, register_command

register_command(
    "/rewind",
    "回退会话到第 N 个用户回合（列出其后的文件产物，不自动回滚）",
    "/rewind <n>",
)
register_command(
    "/fork",
    "从第 N 个用户回合分叉到新会话（可选 n，默认当前）",
    "/fork [n]",
)


@command_handler("/rewind")
def _cmd_rewind(*, args: str, session_state: dict, **kwargs: Any) -> str:
    repl = session_state.get("_repl")
    if repl is None:
        return "❌ /rewind 需要交互会话"
    try:
        n = int(args.strip())
    except ValueError:
        return "用法: /rewind <n>（n 为用户回合序号）"

    ok, artifacts = repl._rewind_to_turn(n)
    if not ok:
        return f"❌ 第 {n} 个用户回合不存在"
    lines = [f"✅ 已回退到第 {n} 个用户回合（上下文已截断，待批门已清除）。"]
    if artifacts:
        lines.append("该点之后的文件产物（未自动回滚，请自行用 git//review 处理）：")
        lines.extend(f"  - {p}" for p in artifacts[:20])
    return "\n".join(lines)


@command_handler("/fork")
def _cmd_fork(*, args: str, session_state: dict, **kwargs: Any) -> str:
    repl = session_state.get("_repl")
    if repl is None:
        return "❌ /fork 需要交互会话"

    arg = args.strip()
    n = int(arg) if arg.isdigit() and int(arg) >= 1 else None

    # 先算被丢弃回合的产物（仍属于旧会话的账本），再切到新会话 id。
    artifacts: list[str] = []
    if n is not None:
        ok, artifacts = repl._rewind_to_turn(n)
        if not ok:
            return "❌ 目标回合不存在"

    old_id = getattr(repl, "_session_id", "") or ""
    # 分叉 = 新会话 id（共享截断后的上下文）。历史已在各自账本里，新会话是
    # 一个新起点，不是一个回放。
    from xenon.repl.repl import _new_session_id

    new_id = _new_session_id()
    repl._session_id = new_id
    repl.agent_context.set("_session_id", new_id)
    repl.ctx_mgr.session_id = new_id
    repl._conversation_id = new_id
    repl._forked_from = old_id

    lines = [
        f"✅ 已分叉到新会话 {new_id}"
        + (f"（父会话 {old_id}）" if old_id else "")
    ]
    if artifacts:
        lines.append("该点之后的文件产物（未自动回滚，请自行用 git//review 处理）：")
        lines.extend(f"  - {p}" for p in artifacts[:20])
    return "\n".join(lines)
