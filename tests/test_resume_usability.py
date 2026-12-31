"""会话恢复可用性修复：CLI 位置参数 + 扁平 credentials 派生模型。"""

from __future__ import annotations

import sys

import yaml


def _run_cli(argv: list[str], monkeypatch) -> dict:
    """跑一次 main.cli() 并拦截结果。"""
    import xenon.main as main_mod

    captured: dict = {}
    monkeypatch.setattr(main_mod, "_cmd_chat", lambda args: captured.setdefault("args", args))
    monkeypatch.setattr(main_mod, "_print_session_list", lambda: captured.setdefault("list", True))
    monkeypatch.setattr(main_mod, "_validate_resume_target", lambda t: t)
    # These tests exercise the built-in editor route; the default route is the
    # TS front-end (covered by tests/test_main_ui_routing.py).
    monkeypatch.setattr(main_mod, "_launch_ts", lambda _args: None)
    monkeypatch.setattr(sys, "argv", ["xenon", *argv])
    main_mod.cli()
    return captured


def test_cli_resume_positional_defaults_to_latest(monkeypatch):
    """"xenon resume"（无参）→ 恢复最近会话（列表第 1 个）。"""
    captured = _run_cli(["resume"], monkeypatch)
    assert captured["args"].resume == "1"


def test_cli_resume_positional_number(monkeypatch):
    captured = _run_cli(["resume", "3"], monkeypatch)
    assert captured["args"].resume == "3"


def test_cli_resume_positional_list_prints_and_exits(monkeypatch):
    captured = _run_cli(["resume", "list"], monkeypatch)
    assert captured == {"list": True}


def test_cli_resume_short_prefix_still_lists_and_restores_sessions(monkeypatch):
    assert _run_cli(["--re", "list"], monkeypatch) == {"list": True}
    assert _run_cli(["--re", "3"], monkeypatch)["args"].resume == "3"


def test_flat_credentials_derive_builtin_models(tmp_path, monkeypatch):
    """credentials.yaml 只写 ``deepseek: sk-...``（无 providers 段）→ 仍派生模型。"""

    from xenon.repl.model_registry import ModelRegistry

    creds = tmp_path / "credentials.yaml"
    creds.write_text("deepseek: sk-test-token\n", encoding="utf-8")

    registry = ModelRegistry()
    registry.load_from_credentials(credentials_path=creds)
    ids = [m.model_id for m in registry.models.values()]
    assert "deepseek/deepseek-v4-pro" in ids
    assert "deepseek/deepseek-v4-flash" in ids


def test_flat_credentials_ignore_unknown_provider(tmp_path):
    """非内置厂商 key（中转站）无离线目录 → 不猜、不注册。"""

    from xenon.repl.model_registry import ModelRegistry

    creds = tmp_path / "credentials.yaml"
    creds.write_text("my-proxy: sk-xxx\n", encoding="utf-8")
    registry = ModelRegistry()
    registry.load_from_credentials(credentials_path=creds)
    assert len(registry.models) == 0


def test_providers_section_still_wins_over_flat(tmp_path):
    """providers 段存在时走原路径，扁平段不重复注册。"""

    from xenon.repl.model_registry import ModelRegistry

    creds = tmp_path / "credentials.yaml"
    creds.write_text(
        yaml.safe_dump(
            {
                "providers": {
                    "deepseek": {
                        "api_key": "sk-a",
                        "base_url": "https://api.deepseek.com/v1",
                        "models": ["deepseek-v4-flash"],
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    registry = ModelRegistry()
    registry.load_from_credentials(credentials_path=creds)
    ids = [m.model_id for m in registry.models.values()]
    assert ids == ["deepseek/deepseek-v4-flash"]


def test_startup_picker_returns_chosen_session(monkeypatch, capsys):
    """门前进会话选择器：选 1 → 固定对应文件；选 0 → None（新对话）。"""

    import rich.prompt as rich_prompt

    import xenon.main as main_mod
    import xenon.repl.session as session_mod

    fake_sessions = [
        {
            "name": "_auto",
            "path": "_auto.json",
            "selection": "saved/auto-version",
            "messages": 3,
            "paradigm": "direct",
            "saved_at": "2026-10-12T12:00:00",
        }
    ]
    monkeypatch.setattr(session_mod, "list_sessions", lambda: fake_sessions)
    monkeypatch.setattr(session_mod, "get_session_age", lambda s: "刚刚")

    class _Stdin:
        def isatty(self):
            return True

    monkeypatch.setattr(main_mod.sys, "stdin", _Stdin())

    class _FakeIntPrompt:
        @staticmethod
        def ask(prompt, choices=None, default=None, show_default=True):
            return default

    monkeypatch.setattr(rich_prompt, "IntPrompt", _FakeIntPrompt)
    assert main_mod._interactive_session_picker() == "saved/auto-version"


def test_startup_picker_new_conversation(monkeypatch):
    import rich.prompt as rich_prompt

    import xenon.main as main_mod
    import xenon.repl.session as session_mod

    monkeypatch.setattr(session_mod, "list_sessions", lambda: [{"name": "_auto", "messages": 1}])
    monkeypatch.setattr(session_mod, "get_session_age", lambda s: "刚刚")

    class _Stdin:
        def isatty(self):
            return True

    monkeypatch.setattr(main_mod.sys, "stdin", _Stdin())

    class _FakeIntPrompt:
        @staticmethod
        def ask(prompt, choices=None, default=None, show_default=True):
            return 0

    monkeypatch.setattr(rich_prompt, "IntPrompt", _FakeIntPrompt)
    assert main_mod._interactive_session_picker() is None


def test_startup_picker_skipped_when_not_tty(monkeypatch):
    import xenon.main as main_mod
    import xenon.repl.session as session_mod

    called = []
    monkeypatch.setattr(session_mod, "list_sessions", lambda: called.append(1) or [])

    class _Stdin:
        def isatty(self):
            return False

    monkeypatch.setattr(main_mod.sys, "stdin", _Stdin())
    assert main_mod._interactive_session_picker() is None
    assert called == []  # 非 TTY 连会话列表都不读


def test_startup_picker_env_kill_switch(monkeypatch):
    import xenon.main as main_mod

    monkeypatch.setenv("XENON_NO_SESSION_PICKER", "1")

    class _Stdin:
        def isatty(self):
            return True

    monkeypatch.setattr(main_mod.sys, "stdin", _Stdin())
    assert main_mod._interactive_session_picker() is None


def test_resume_replays_conversation(capsys):
    """恢复后把历史对话回放到终端：用户/助手消息可见。"""

    from xenon.repl.command_groups.session import _render_resumed_conversation

    _render_resumed_conversation(
        [
            {"role": "user", "content": "帮我调研海能达"},
            {"role": "assistant", "content": "结论如下…", "model_used": "deepseek-v4-pro"},
        ],
        2,
    )
    out = capsys.readouterr().out
    assert "已恢复的对话" in out
    assert "帮我调研海能达" in out
    assert "结论如下…" in out
    assert "deepseek-v4-pro" in out


def test_resume_replay_folds_long_content(capsys):
    from xenon.repl.command_groups.session import _render_resumed_conversation

    long = "x" * 5000
    _render_resumed_conversation([{"role": "assistant", "content": long}], 1)
    out = capsys.readouterr().out
    assert "内容过长，显示已折叠" in out
    assert "x" * 5000 not in out


def test_resume_replay_folds_old_messages(capsys):
    from xenon.repl.command_groups.session import _render_resumed_conversation

    history = [{"role": "user", "content": f"m{i}"} for i in range(15)]
    _render_resumed_conversation(history, 15)
    out = capsys.readouterr().out
    assert "较早的 3 条消息未回放" in out
    assert "m0" not in out
    assert "m14" in out


def test_numbered_startup_uses_save_order_and_only_load_counts_access(
    tmp_path, monkeypatch, capsys,
):
    import json

    import rich.prompt

    import xenon.main as main
    import xenon.repl.session as sessions
    from xenon.repl.command_groups.session import _cmd_resume
    from xenon.repl.repl import REPL

    monkeypatch.setattr(sessions, "SESSIONS_DIR", tmp_path)
    monkeypatch.delenv("XENON_NO_SESSION_PICKER", raising=False)
    monkeypatch.setattr(main.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(rich.prompt.IntPrompt, "ask", lambda *a, **kw: 1)

    def save(name, timestamp, visits):
        path = sessions.save_session(name, [{"role": "user", "content": name}], {}, {})
        data = json.loads(path.read_text(encoding="utf8"))
        data.update(saved_at_ts=timestamp, access_count=visits)
        path.write_text(json.dumps(data), encoding="utf8")
        return path

    old = save("popular", 100, 70)
    newest = save("recent", 200, 0)
    assert sessions.list_sessions()[0]["name"] == "popular"
    main._print_session_list()
    table = capsys.readouterr().out
    assert table.index("recent") < table.index("popular")
    chosen = main._interactive_session_picker()
    picker = capsys.readouterr().out
    assert picker.index("recent") < picker.index("popular")
    target = main._validate_resume_target("1")
    assert main._validate_resume_target("recent") == target
    assert json.loads(old.read_text(encoding="utf8"))["access_count"] == 70
    assert json.loads(newest.read_text(encoding="utf8"))["access_count"] == 0

    # A save after the picker was drawn must not change what the user chose.
    interactive = REPL()
    _cmd_resume(args="", session_state={"_repl": interactive})
    save("another", 300, 0)
    _cmd_resume(args="1", session_state={"_repl": interactive})
    assert interactive.ctx_mgr.history[-1].content == "recent"
    for index, arg in enumerate((chosen, target), 2):
        repl = REPL()
        _cmd_resume(args=arg, session_state={"_repl": repl})
        assert repl.ctx_mgr.history[-1].content == "recent"
        assert json.loads(newest.read_text(encoding="utf8"))["access_count"] == index

    # Another terminal may also replace the very same save slot.
    replacement = json.loads(newest.read_text(encoding="utf8"))
    replacement["history"][0]["content"] = "different conversation"
    newest.write_text(json.dumps(replacement), encoding="utf8")
    assert "重新选择" in _cmd_resume(args=chosen, session_state={"_repl": REPL()})
    assert json.loads(newest.read_text(encoding="utf8"))["access_count"] == 3


def test_resume_does_not_credit_invalid_history_or_replaced_save(tmp_path, monkeypatch):
    import json

    import xenon.repl.session as sessions
    from xenon.repl.command_groups.session import _cmd_resume
    from xenon.repl.repl import REPL

    monkeypatch.setattr(sessions, "SESSIONS_DIR", tmp_path)
    path = sessions.save_session("broken", [{"role": "user", "content": 1}], {}, {})
    for arg in ("1", "broken"):
        result = _cmd_resume(args=arg, session_state={"_repl": REPL()})
        assert "恢复失败" in result
        assert json.loads(path.read_text(encoding="utf8"))["access_count"] == 0

    previous = sessions.resume_sessions()[0]["selection"]
    sessions.save_session("broken", [{"role": "user", "content": "new"}], {}, {})
    sessions.touch_session(path, expected=previous)
    current = json.loads(path.read_text(encoding="utf8"))
    assert current["access_count"] == 0
    assert current["history"][0]["content"] == "new"
