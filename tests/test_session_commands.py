"""Regression tests for the session slash-command group boundary."""

from __future__ import annotations

import pytest

from xenon.repl.command_groups.session import (
    _cmd_clear,
    _cmd_compact,
    _cmd_config,
    _cmd_context,
    _cmd_help,
    _cmd_history,
    _cmd_load,
    _cmd_resume,
    _cmd_save,
    _cmd_sessions,
    _cmd_undo,
)
from xenon.repl.commands import (
    _cmd_clear as legacy_clear,
)
from xenon.repl.commands import (
    _cmd_compact as legacy_compact,
)
from xenon.repl.commands import (
    _cmd_config as legacy_config,
)
from xenon.repl.commands import (
    _cmd_context as legacy_context,
)
from xenon.repl.commands import (
    _cmd_exit as legacy_exit,
)
from xenon.repl.commands import (
    _cmd_help as legacy_help,
)
from xenon.repl.commands import (
    _cmd_history as legacy_history,
)
from xenon.repl.commands import (
    _cmd_load as legacy_load,
)
from xenon.repl.commands import (
    _cmd_resume as legacy_resume,
)
from xenon.repl.commands import (
    _cmd_save as legacy_save,
)
from xenon.repl.commands import (
    _cmd_sessions as legacy_sessions,
)
from xenon.repl.commands import (
    _cmd_undo as legacy_undo,
)


def test_session_group_preserves_legacy_command_exports():
    """Verify that the re-exported names in commands.py point to the real
    implementations in command_groups.session."""
    assert legacy_clear is _cmd_clear
    assert legacy_compact is _cmd_compact
    assert legacy_config is _cmd_config
    assert legacy_context is _cmd_context
    assert legacy_help is _cmd_help
    assert legacy_history is _cmd_history
    assert legacy_load is _cmd_load
    assert legacy_resume is _cmd_resume
    assert legacy_save is _cmd_save
    assert legacy_sessions is _cmd_sessions
    assert legacy_undo is _cmd_undo


def test_legacy_exit_is_still_reachable():
    """_cmd_exit must still raise ExitSignal correctly."""
    from xenon.repl.command_registry import ExitSignal

    assert legacy_exit is not None
    with pytest.raises(ExitSignal):
        legacy_exit()


def test_help_no_args_lists_commands():
    result = _cmd_help(args="")
    assert "可用命令" in result


def test_help_unknown_command():
    result = _cmd_help(args="nonexistent_cmd")
    assert "未知命令" in result


def test_sessions_no_repl():
    result = _cmd_sessions()
    # Without a REPL session, should just try to list — will return
    # either empty or list of saved sessions
    assert isinstance(result, str)


def test_undo_no_ctx_mgr():
    from xenon.repl.context_manager import ContextManager

    ctx = ContextManager()
    result = _cmd_undo(ctx_mgr=ctx)
    assert "没有可回退的状态" in result


def test_clear_needs_confirm():
    """In non-interactive mode without XENON_ASSUME_YES, clear defaults to
    the command's default=True, so it should proceed."""
    from xenon.repl.context_manager import ContextManager

    ctx = ContextManager()
    result = _cmd_clear(ctx_mgr=ctx)
    # With default=True, non-interactive fallback proceeds
    assert "已清空" in result


def test_context_shows_stats():
    from xenon.repl.context_manager import ContextManager

    ctx = ContextManager()
    result = _cmd_context(ctx_mgr=ctx, session_state={})
    assert "消息总数" in result
    assert "估算 Token" in result


def test_config_no_args():
    from xenon.repl.model_registry import ModelRegistry

    reg = ModelRegistry()
    result = _cmd_config(args="", registry=reg)
    assert "当前配置" in result


def test_history_no_router():
    result = _cmd_history(args="", session_state={})
    assert "路由历史不可用" in result


def test_save_needs_name():
    from xenon.repl.context_manager import ContextManager
    from xenon.repl.model_registry import ModelRegistry

    ctx = ContextManager()
    reg = ModelRegistry()
    result = _cmd_save(args="", ctx_mgr=ctx, session_state={}, registry=reg)
    assert "用法" in result


def test_load_needs_name():
    from xenon.repl.context_manager import ContextManager
    from xenon.repl.model_registry import ModelRegistry

    ctx = ContextManager()
    reg = ModelRegistry()
    result = _cmd_load(args="", ctx_mgr=ctx, session_state={}, registry=reg)
    assert "用法" in result


def test_resume_no_repl():
    result = _cmd_resume(args="", session_state={})
    assert "REPL 实例不可用" in result or "没有已保存的会话" in result


def test_resume_order_is_stable_against_access_heat():
    """M7: the numbered /resume list must not reorder between listing and index.

    ``list_sessions`` ranks by access heat; a load bumps ``access_count``, so a
    heat-ranked index could point at a different session than the user saw.
    The resume order keys on immutable save-time instead.
    """
    from xenon.repl.session import resume_order as _resume_order

    hot_old = {
        "name": "old-but-hot",
        "saved_at_ts": 100,
        "access_count": 999,
        "accessed_at_ts": 100,
    }
    newest = {
        "name": "newest",
        "saved_at_ts": 300,
        "access_count": 0,
        "accessed_at_ts": 300,
    }
    middle = {
        "name": "middle",
        "saved_at_ts": 200,
        "access_count": 0,
        "accessed_at_ts": 200,
    }

    assert [s["name"] for s in _resume_order([hot_old, newest, middle])] == [
        "newest",
        "middle",
        "old-but-hot",
    ]
    # A tie on save-time falls back to name, not to heat.
    twin_a = {"name": "a", "saved_at_ts": 150, "access_count": 0}
    twin_b = {"name": "b", "saved_at_ts": 150, "access_count": 999}
    assert [s["name"] for s in _resume_order([twin_b, twin_a])] == ["a", "b"]


def test_compact_no_args():
    from xenon.repl.context_manager import ContextManager
    from xenon.repl.model_registry import ModelRegistry

    ctx = ContextManager()
    reg = ModelRegistry()
    # compact may fail without model, just check it returns a string
    result = _cmd_compact(args="", ctx_mgr=ctx, registry=reg)
    assert isinstance(result, str)


def test_compact_says_uncompressed_when_there_is_nothing_to_fold():
    """A manual /compact with only the retained window is a no-op.

    The command used to print "✅ 对话已压缩" anyway; measured through the real
    front-end the token count did not move, so the success line was false.
    """

    from xenon.repl.context_manager import ContextManager
    from xenon.repl.model_registry import ModelRegistry

    ctx = ContextManager()
    reg = ModelRegistry()
    ctx.add_user_message("你好")
    ctx.add_assistant_message("你好，有什么可以帮你？")

    result = _cmd_compact(args="", ctx_mgr=ctx, registry=reg)

    assert "未压缩" in result
    assert "对话已压缩" not in result


def test_compact_reports_the_token_drop_when_it_really_folds():
    from xenon.repl.context_manager import ContextManager
    from xenon.repl.model_registry import ModelRegistry

    ctx = ContextManager()
    reg = ModelRegistry()
    for index in range(8):
        ctx.add_user_message(f"question {index} " + "x" * 200)
        ctx.add_assistant_message(f"answer {index} " + "y" * 200)

    before = ctx.stats()["estimated_tokens"]
    result = _cmd_compact(args="", ctx_mgr=ctx, registry=reg)
    after = ctx.stats()["estimated_tokens"]

    assert "对话已压缩" in result
    assert after < before
    assert f"{before:,}" in result and f"{after:,}" in result
