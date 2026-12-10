"""Session and context management slash commands.

This group covers REPL lifecycle (exit, help), conversation state (undo, clear,
compact), session persistence (save, load, sessions, resume), routing history,
context inspection, and configuration inspection.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from xenon.repl.command_groups.common import confirm_action
from xenon.repl.command_registry import (
    COMMANDS,
    ExitSignal,
    command_handler,
    register_command,
)

if TYPE_CHECKING:
    from xenon.repl.context_manager import ContextManager
    from xenon.repl.model_registry import ModelRegistry


# /exit ────────────────────────────────────────────────────

# One name, one line in /help.  /quit and /bye were the same function under
# three names, so the command list showed three rows for one action.
register_command("/exit", "退出 Xenon", "/exit")


@command_handler("/exit")
def _cmd_exit(**kwargs: Any) -> str:
    raise ExitSignal("bye")


# /dashboard ───────────────────────────────────────────────

# The panel itself lives in the TS front-end (it renders that process's
# SessionController).  The metadata is registered here so /help and completion
# agree across both front-ends; the handler is what a non-TS entry prints.
register_command(
    "/dashboard",
    "打开本地 Web 面板（TS 前端；终端与浏览器共享同一会话）",
    "/dashboard",
)


@command_handler("/dashboard")
def _cmd_dashboard(**kwargs: Any) -> str:
    return (
        "仪表盘由 TS 前端提供：在 xenon 交互界面输入 /dashboard，"
        "或启动时加 --dashboard。\n"
        "它只监听 127.0.0.1，并随会话结束而停止；Python 编辑器界面不支持。"
    )


# /help ────────────────────────────────────────────────────

register_command("/help", "显示所有可用命令", "/help [command_name]")


@command_handler("/help")
def _cmd_help(*, args: str, **kwargs: Any) -> str:
    if args:
        # Accept both ``/help mcp`` and ``/help /mcp`` — the usage line tells a
        # person to pass a command name, and the name they see elsewhere is
        # spelled with a slash.  Blindly prefixing turned that into ``//mcp``.
        name = args.strip()
        if not name.startswith("/"):
            name = f"/{name}"
        cmd = COMMANDS.get(name)
        if cmd:
            return f"{cmd['description']}\n用法: {cmd['usage']}"
        return f"未知命令: {name}"

    lines = ["可用命令:\n"]
    for name, info in COMMANDS.items():
        lines.append(f"  {name:<20} {info['description']}")
    lines.append("\n输入 /help <command> 查看详细用法")
    return "\n".join(lines)


# /history ──────────────────────────────────────────────────

register_command("/history", "查看路由调度历史（v0.4.0）", "/history [N]")


@command_handler("/history")
def _cmd_history(*, args: str, session_state: dict, **kwargs: Any) -> str:
    """v0.4.0: 显示最近的路由决策历史."""
    router = session_state.get("auto_router")
    if not router or not hasattr(router, "history"):
        return "路由历史不可用（自动路由尚未初始化）。"

    n_str = args.strip()
    try:
        n = int(n_str) if n_str else 10
    except ValueError:
        return "用法: /history [N]\nN 是要显示的记录条数（默认 10）。"

    records = router.history.recent(n)
    if not records:
        return "路由历史为空。发送一些任务后再查看。"

    lines = [f"[bold]最近 {len(records)} 条路由记录:[/bold]\n"]
    for i, r in enumerate(records, 1):
        dt = datetime.fromtimestamp(r.timestamp).strftime("%H:%M:%S")
        tier_info = f" 层级={r.task_tier}" if r.task_tier is not None else ""
        lines.append(
            f"  {i}. [{dt}] 意图={r.intent or '?'} 复杂度={r.complexity:.2f}{tier_info}"
        )
        lines.append(f"     输入: {r.user_input_preview}")
        if r.selected_models:
            model_strs = []
            for m, s in zip(
                r.selected_models, r.scores or [0.0] * len(r.selected_models), strict=False
            ):
                model_strs.append(f"{m}({s:.1f})")
            lines.append(f"     模型: {', '.join(model_strs)}")
        lines.append("")
    return "\n".join(lines)


# /undo ────────────────────────────────────────────────────

register_command("/undo", "回退到上一个对话状态", "/undo")


@command_handler("/undo")
def _cmd_undo(*, ctx_mgr: ContextManager, **kwargs: Any) -> str:
    if ctx_mgr.undo():
        stats = ctx_mgr.stats()
        return f"✅ 已回退。剩余消息: {stats['total_messages']}"
    return "❌ 没有可回退的状态"


# /clear ───────────────────────────────────────────────────

register_command("/clear", "清空对话历史", "/clear")


@command_handler("/clear")
def _cmd_clear(*, ctx_mgr: ContextManager, **kwargs: Any) -> str:
    if not confirm_action("确认清空全部对话历史？", default=True):
        return "已取消"
    ctx_mgr.clear()
    # 清空历史后旧的“回复继续”承诺失效，避免用过期上下文续接。
    repl = (kwargs.get("session_state") or {}).get("_repl")
    if repl is not None:
        repl._pending_action = None
        # A cleared conversation is a new identity; the next auto-save will
        # archive the previous _auto slot instead of overwriting it.
        repl._conversation_id = uuid.uuid4().hex
    return "✅ 对话历史已清空"


# /save ────────────────────────────────────────────────────

register_command("/save", "保存当前会话", "/save <session_name>")


@command_handler("/save")
def _cmd_save(
    *,
    args: str,
    ctx_mgr: ContextManager,
    session_state: dict,
    registry: ModelRegistry,
    **kwargs: Any,
) -> str:
    from xenon.repl.session import save_session

    name = args.strip()
    if not name:
        return "用法: /save <session_name>"

    history = ctx_mgr.export_history()
    agent_ctx = session_state.get("agent_context")
    ctx_store = agent_ctx.to_dict() if agent_ctx else {}

    from xenon.repl.kernel_evidence import snapshot_for_session

    repl = session_state.get("_repl")
    kernel_evidence = snapshot_for_session(repl) if repl is not None else None
    extra = {
        "working_memory": ctx_mgr.get_working_memory(),
        "tool_results": ctx_mgr.export_tool_manifest(),
        "cwd": str(Path.cwd()),
        "conversation_id": getattr(repl, "_conversation_id", ""),
        "plan_mode": bool(getattr(repl, "_plan_mode_active", False)),
    }
    if kernel_evidence is not None:
        extra["kernel_evidence"] = kernel_evidence

    path = save_session(
        name,
        history,
        ctx_store,
        registry.export_config(),
        extra=extra,
    )
    return f"✅ 会话已保存: {path}"


# /load ────────────────────────────────────────────────────

register_command("/load", "加载已保存的会话", "/load <session_name>")


@command_handler("/load")
def _cmd_load(
    *,
    args: str,
    ctx_mgr: ContextManager,
    session_state: dict,
    registry: ModelRegistry,
    **kwargs: Any,
) -> str:
    from xenon.engine.context import AgentContext
    from xenon.repl.session import load_session, model_config_models

    name = args.strip()
    if not name:
        return "用法: /load <session_name>"

    try:
        data = load_session(name)
    except FileNotFoundError as exc:
        return f"❌ {exc}"

    if not confirm_action(
        f"加载会话 '{name}' 将覆盖当前对话历史，确认？", default=False
    ):
        return "已取消"

    history = data.get("history", [])
    if not isinstance(history, list):
        return "❌ 加载失败: 会话 history 格式无效。"
    if not all(
        isinstance(msg, dict)
        and isinstance(msg.get("role"), str)
        and isinstance(msg.get("content"), str)
        for msg in history
    ):
        return "❌ 加载失败: 会话消息格式无效。"
    extra = data.get("extra", {})
    if not isinstance(extra, dict):
        extra = {}
    working_memory = extra.get("working_memory", {})
    if not isinstance(working_memory, dict):
        working_memory = {}
    repl = session_state.get("_repl")
    if repl is not None:
        repl._conversation_id = str(extra.get("conversation_id") or uuid.uuid4().hex)
        repl._plan_mode_active = bool(extra.get("plan_mode"))
    from xenon.repl.session import remap_workspace_paths

    saved_cwd = extra.get("cwd")
    remap_note = ""
    if isinstance(saved_cwd, str) and saved_cwd and saved_cwd != str(Path.cwd()):
        working_memory, remapped_paths = remap_workspace_paths(
            working_memory, old_cwd=saved_cwd, new_cwd=str(Path.cwd())
        )
        if remapped_paths:
            remap_note = f"\n  已自动映射 {len(remapped_paths)} 个仍存在的旧路径。"
    context_store = data.get("context", {})
    if not isinstance(context_store, dict):
        context_store = {}
    ctx_mgr.save_snapshot()
    ctx_mgr.history.clear()
    for msg in history:
        ctx_mgr.add_message(
            msg["role"],
            msg["content"],
            model_used=msg.get("model_used"),
            node_id=msg.get("node_id"),
            metadata=msg.get("metadata", {}),
            task_tier=msg.get("task_tier", 3),
            turn_type=msg.get("turn_type"),
            semantic_group_id=msg.get("semantic_group_id"),
        )
    ctx_mgr.replace_working_memory(working_memory)
    ctx_mgr.restore_tool_manifest(extra.get("tool_results"))

    restored_context = AgentContext(initial=context_store)
    session_state["agent_context"] = restored_context
    repl = session_state.get("_repl")
    recovery_notice = ""
    if repl is not None:
        repl.agent_context = restored_context
        restored_context.set_tool_checkpoint_callback(repl._persist_tool_checkpoint)
        from xenon.repl.kernel_evidence import restore_session_pointer

        restore_session_pointer(repl, extra)
        from xenon.nodes.tool_executor import recover_tool_execution_checkpoint

        recovery_notice = recover_tool_execution_checkpoint(restored_context)

    model_config = data.get("model_config", {})
    if not isinstance(model_config, dict):
        model_config = {}
    # Restore every field the registry knows, not just model_id + alias: the
    # earlier read dropped api_key/base_url/max_tokens/temperature/weight, so a
    # /load silently returned a differently-configured model than the one saved.
    _ADD_MODEL_FIELDS = (
        "api_key",
        "base_url",
        "max_tokens",
        "temperature",
        "reasoning_effort",
        "context_window",
        "weight",
    )
    for alias, mcfg in model_config_models(model_config).items():
        model_id = mcfg.get("model_id")
        if not model_id:
            continue
        kwargs = {k: mcfg[k] for k in _ADD_MODEL_FIELDS if mcfg.get(k) is not None}
        registry.add_model(model_id, alias, **kwargs)

    from xenon.repl.session import cwd_change_notice

    cwd_notice = cwd_change_notice(extra) + remap_note
    if cwd_notice and repl is not None:
        try:
            repl.ctx_mgr.set_context_message("resume_cwd", cwd_notice, stable=True)
        except Exception:  # noqa: BLE001 — 提示失败不影响加载
            pass

    result = f"✅ 会话 '{name}' 已加载。消息数: {len(ctx_mgr.history)}"
    if recovery_notice:
        result += f"\n{recovery_notice}"
    if cwd_notice:
        result += f"\n{cwd_notice}"
    return result


# /sessions ────────────────────────────────────────────────

register_command("/sessions", "列出所有已保存的会话", "/sessions")


@command_handler("/sessions")
def _cmd_sessions(**kwargs: Any) -> str:
    from xenon.repl.session import list_sessions

    sessions = list_sessions()
    if not sessions:
        return "暂无已保存的会话。"

    lines = ["已保存的会话:\n"]
    for s in sessions:
        lines.append(
            f"  {s['name']:<20} {s['saved_at'][:19]}  ({s['messages']} 条消息)"
        )
    return "\n".join(lines)


# /resume ──────────────────────────────────────────────────

register_command("/resume", "列出 / 恢复保存的会话", "/resume [序号或名称]")


def _resume_order(sessions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Stable order for the numbered /resume list (M7).

    ``list_sessions`` ranks by access heat (``access_count * 10 - age``), which
    ``touch_session`` changes on every load.  Listing and "resume by index" are
    two separate commands, so a heat-ranked index can point at a different
    session than the one the user saw.  Save-time is immutable across loads:
    newest save first, name as the tiebreak.
    """
    return sorted(
        sessions,
        key=lambda s: (-int(s.get("saved_at_ts") or 0), str(s.get("name") or "")),
    )


@command_handler("/resume")
def _cmd_resume(*, args: str, session_state: dict, **kwargs: Any) -> str:
    """断点恢复：列出所有会话，或按序号/名称加载指定会话。"""
    from xenon.repl.session import (
        _load_and_migrate,
        get_session_age,
        list_sessions,
        load_session,
        session_display_name,
        touch_session,
    )

    repl = session_state.get("_repl")
    if not repl:
        return "❌ REPL 实例不可用。"

    arg = args.strip()

    if not arg:
        sessions = _resume_order(list_sessions())
        if not sessions:
            return "没有已保存的会话。使用 /save <名称> 手动保存，或退出时自动保存。"

        from rich.console import Console as RichConsole
        from rich.table import Table

        table = Table(
            title="已保存的会话 · 输入 /resume <序号> 恢复",
            border_style="dim #64748b",
        )
        table.add_column("#", style="bold cyan", width=3, justify="right")
        table.add_column("名称", style="#67e8f9", max_width=32)
        table.add_column("时间", style="dim #94a3b8", width=12)
        table.add_column("消息", justify="right", width=6)
        # The saved ``paradigm`` is the phase profile the session last ran,
        # not a selectable mode.  Every session resumes into the one loop, so
        # showing the old preset name here would reintroduce the menu the
        # single-loop change removed.
        table.add_column("循环", style="dim", width=10)

        for i, s in enumerate(sessions, 1):
            display_name = session_display_name(s)
            age = get_session_age(s) or s["saved_at"][:16]
            table.add_row(
                str(i),
                display_name,
                age,
                str(s["messages"]),
                "单循环",
            )

        console_out = RichConsole()
        console_out.print()
        console_out.print(table)
        return ""

    sessions = _resume_order(list_sessions())
    if arg.isdigit():
        idx = int(arg)
        if idx < 1 or idx > len(sessions):
            return f"❌ 序号 {idx} 超出范围（共 {len(sessions)} 个会话）。"
        # Fix #75: 直接从路径加载，避免 name 字段与实际文件名不匹配
        session_path = Path(sessions[idx - 1]["path"])
        try:
            data = _load_and_migrate(session_path)
        except FileNotFoundError:
            return f"❌ 会话文件不存在: {session_path}"
        # 按序号恢复也是一次真实加载。_load_and_migrate 本身不计访问
        # （它被 list_sessions 循环调用，计在那里会让列一次表就把所有会话
        # 计数全加一），所以这里显式补记，与按名称恢复的口径保持一致。
        touch_session(session_path)
    else:
        # 命名模式：通过 load_session(name) 加载
        try:
            data = load_session(arg)
        except FileNotFoundError:
            return f"❌ 会话 '{arg}' 不存在。使用 /resume (无参数) 查看全部。"

    try:
        history = data.get("history", [])
        if not isinstance(history, list):
            return "❌ 恢复失败: 会话 history 格式无效。"
        if not all(
            isinstance(msg, dict)
            and isinstance(msg.get("role"), str)
            and isinstance(msg.get("content"), str)
            for msg in history
        ):
            return "❌ 恢复失败: 会话消息格式无效。"
        extra = data.get("extra", {})
        if not isinstance(extra, dict):
            extra = {}
        repl._conversation_id = str(extra.get("conversation_id") or uuid.uuid4().hex)
        repl._plan_mode_active = bool(extra.get("plan_mode"))
        working_memory = extra.get("working_memory", {})
        if not isinstance(working_memory, dict):
            working_memory = {}
        from xenon.repl.session import remap_workspace_paths

        saved_cwd = extra.get("cwd")
        remap_note = ""
        if isinstance(saved_cwd, str) and saved_cwd and saved_cwd != str(Path.cwd()):
            working_memory, remapped_paths = remap_workspace_paths(
                working_memory, old_cwd=saved_cwd, new_cwd=str(Path.cwd())
            )
            if remapped_paths:
                remap_note = f"\n  已自动映射 {len(remapped_paths)} 个仍存在的旧路径。"
        model_config = data.get("model_config", {})
        if not isinstance(model_config, dict):
            model_config = {}
        context_store = data.get("context", {})
        if not isinstance(context_store, dict):
            context_store = {}
        repl.ctx_mgr.clear()
        repl._pending_action = None  # 恢复新会话后不继承旧承诺
        if history:
            for msg in history:
                repl.ctx_mgr.add_message(
                    msg.get("role", "user"),
                    msg.get("content", ""),
                    model_used=msg.get("model_used"),
                    node_id=msg.get("node_id"),
                    metadata=msg.get("metadata", {}),
                    task_tier=msg.get("task_tier", 3),
                    turn_type=msg.get("turn_type"),
                    semantic_group_id=msg.get("semantic_group_id"),
                )
        repl.ctx_mgr.replace_working_memory(working_memory)
        repl.ctx_mgr.restore_tool_manifest(extra.get("tool_results"))

        from xenon.engine.context import AgentContext
        from xenon.nodes.tool_executor import recover_tool_execution_checkpoint

        restored_context = AgentContext(initial=context_store)
        repl.agent_context = restored_context
        repl._session_state["agent_context"] = restored_context
        # M8：会话身份要回到唯一真相源。context_store 存的是保存那一刻的
        # ``_session_id``；不写回会让 agent_context 拿着旧 id，而
        # ``repl._session_id``/``ctx_mgr.session_id`` 仍是本进程新生成的，
        # ``_session_id_of`` 读旧、tool-result 缓存键用新，MCP 工具契约缓存键
        # 与工具结果缓存键就此分叉。resume 是续接同一会话，身份必须一致。
        saved_session_id = str(
            restored_context.get("_session_id")
            or getattr(repl, "_conversation_id", "")
            or getattr(repl, "_session_id", "")
        )
        repl._session_id = saved_session_id
        repl.ctx_mgr.session_id = saved_session_id
        from xenon.repl.kernel_evidence import restore_session_pointer

        restore_session_pointer(repl, extra)
        restored_context.set_tool_checkpoint_callback(repl._persist_tool_checkpoint)
        recovery_notice = recover_tool_execution_checkpoint(restored_context)

        from xenon.repl.session import model_config_models

        models = model_config_models(model_config)
        if models and repl.model_pool.is_empty():
            repl.model_pool.from_config(models)

        from xenon.repl.session import cwd_change_notice

        cwd_notice = cwd_change_notice(extra) + remap_note
        if cwd_notice:
            try:
                repl.ctx_mgr.set_context_message("resume_cwd", cwd_notice, stable=True)
            except Exception:  # noqa: BLE001 — 提示失败不影响恢复
                pass

        age = get_session_age(data) or "未知时间"
        msgs = len(history)
        _render_resumed_conversation(history, msgs)
        # The saved ``paradigm`` is a phase profile of the one loop; printing
        # it as "模式: direct" made a resumed session look like a second
        # execution model.  The loop label is the fact that is still true.
        result = f"✅ 已恢复会话 ({age}) · {msgs} 条消息 · 循环: 单循环"
        if recovery_notice:
            result += f"\n{recovery_notice}"
        if cwd_notice:
            result += f"\n{cwd_notice}"
        return result

    except Exception as exc:
        return f"❌ 恢复失败: {exc}"


# /context ─────────────────────────────────────────────────

register_command("/context", "显示当前上下文状态", "/context")


@command_handler("/context")
def _cmd_context(
    *,
    ctx_mgr: ContextManager,
    session_state: dict,
    **kwargs: Any,
) -> str:
    stats = ctx_mgr.stats()
    lines = [
        "上下文状态:\n",
        f"  消息总数: {stats['total_messages']}",
        f"  用户消息: {stats['user_messages']}",
        f"  助手消息: {stats['assistant_messages']}",
        f"  估算 Token: {stats['estimated_tokens']:,} / {stats['max_tokens']:,} ({stats['usage_ratio']})",
        f"  可回退次数: {stats['undo_available']}",
        f"  需要压缩: {'⚠️ 是' if stats['needs_compact'] else '否'}",
    ]

    agent_ctx = session_state.get("agent_context")
    if agent_ctx and agent_ctx.to_dict():
        lines.append("\nAgentContext 变量:")
        for k, v in agent_ctx.items():
            preview = str(v)[:100]
            lines.append(f"  {k}: {preview}")

    return "\n".join(lines)


# /compact ─────────────────────────────────────────────────

register_command(
    "/compact", "压缩对话历史，释放 context window", "/compact [自定义摘要]"
)


@command_handler("/compact")
def _cmd_compact(
    *,
    args: str,
    ctx_mgr: ContextManager,
    registry: ModelRegistry,
    **kwargs: Any,
) -> str:
    summary = args.strip() if args.strip() else None
    # No manual text -> deterministic structured summary, no LLM call.
    if summary is None:
        summary = ctx_mgr.structured_summary()
    model_ids = None
    before_tokens = ctx_mgr.stats()["estimated_tokens"]
    result = ctx_mgr.compact(summary, model_priority=model_ids)
    stats = ctx_mgr.stats()

    # P3-Low 2.9: 提供快照持久化状态反馈
    snapshot_info = ""
    if hasattr(ctx_mgr, "_last_snapshot_path") and ctx_mgr._last_snapshot_path:
        snapshot_info = f"\n📝 快照已保存: {ctx_mgr._last_snapshot_path}"
    elif hasattr(ctx_mgr, "_last_snapshot_error") and ctx_mgr._last_snapshot_error:
        snapshot_info = f"\n⚠️  快照保存失败: {ctx_mgr._last_snapshot_error}"

    # 格式化 usage_ratio（现在是 float 而非字符串）
    usage_ratio = stats["usage_ratio"]
    usage_str = (
        f"{usage_ratio:.1%}"
        if isinstance(usage_ratio, (int, float))
        else str(usage_ratio)
    )

    # Nothing older than the retained window is a legitimate no-op; saying
    # "已压缩" there told the user their context shrank when it had not.
    if not getattr(ctx_mgr, "_last_compact_changed", False):
        return (
            f"· 未压缩：最近几轮仍完整保留，当前没有可折叠的早期对话"
            f"（Token 仍为 {stats['estimated_tokens']:,}）。\n{result}"
        )
    return (
        f"✅ 对话已压缩。Token: {before_tokens:,} → "
        f"{stats['estimated_tokens']:,} ({usage_str}){snapshot_info}\n\n摘要:\n{result}"
    )


# /config ──────────────────────────────────────────────────

register_command("/config", "查看或保存当前配置", "/config [save <path>]")


_SECRET_KEY_SUFFIXES = ("api_key", "auth_token", "token", "secret", "password")


def _redact_secrets(value: Any) -> Any:
    """Mask credentials in a config dump.

    ``/config`` prints into terminal scrollback, screenshots and pasted logs.
    A displayed key is a leaked key; the saved file still has the real one.
    """

    if isinstance(value, dict):
        redacted: dict[Any, Any] = {}
        for key, item in value.items():
            if isinstance(key, str) and key.lower().endswith(_SECRET_KEY_SUFFIXES):
                text = str(item)
                redacted[key] = f"{text[:4]}****" if len(text) > 4 else "****"
            else:
                redacted[key] = _redact_secrets(item)
        return redacted
    if isinstance(value, list):
        return [_redact_secrets(item) for item in value]
    return value


@command_handler("/config")
def _cmd_config(*, args: str, registry: ModelRegistry, **kwargs: Any) -> str:
    parts = args.split()
    if parts and parts[0] == "save":
        path = parts[1] if len(parts) > 1 else "xenon_session.yaml"
        registry.save_to_file(path)
        return f"✅ 配置已保存到: {path}"

    import json

    config = registry.export_config()
    return f"当前配置:\n{json.dumps(_redact_secrets(config), indent=2, ensure_ascii=False)}"


def _render_resumed_conversation(history: list[dict], msgs: int) -> None:
    """恢复后把对话内容回放到终端（pi/Claude Code 式：恢复即可见历史）。

    每条消息内容封顶 4000 字符，超出折叠并诚实标注；较早的消息折叠
    不打印（但已全部进入上下文，继续对话不受影响）。
    """
    if not history:
        return
    MAX_PER_MESSAGE = 4000
    MAX_MESSAGES = 12
    from rich.console import Console as _Console

    console_out = _Console()
    visible = history[-MAX_MESSAGES:]
    folded = len(history) - len(visible)
    console_out.print(f"\n[dim]───── 已恢复的对话（{msgs} 条消息）─────[/dim]")
    if folded:
        console_out.print(
            f"[dim]… 较早的 {folded} 条消息未回放（已在上下文中）[/dim]"
        )
    for msg in visible:
        role = msg.get("role")
        content = str(msg.get("content") or "")
        if len(content) > MAX_PER_MESSAGE:
            content = content[:MAX_PER_MESSAGE] + "\n…（内容过长，显示已折叠）"
        if role == "user":
            console_out.print(f"[bold cyan]❯ {content}[/bold cyan]")
        elif role == "assistant":
            model = msg.get("model_used") or "assistant"
            console_out.print(f"[dim]● {model}[/dim]")
            console_out.print(content)
        else:
            console_out.print(f"[dim][{role}] {content}[/dim]")
    console_out.print("[dim]───── 回放结束，直接输入即可继续 ─────[/dim]\n")
