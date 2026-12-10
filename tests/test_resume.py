"""v0.4.0 Step 14: Session resume tests."""

from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path

from tests.platform_utils import assert_posix_mode
from xenon.repl.session import (
    AUTO_SESSION_NAME,
    SESSION_TTL_DAYS,
    auto_save,
    cleanup_expired_sessions,
    get_auto_session,
    get_session_age,
    load_session,
    save_session,
)


class TestAutoSave:
    def test_auto_save_creates_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 覆盖 SESSIONS_DIR
            import xenon.repl.session as mod

            old_dir = mod.SESSIONS_DIR
            mod.SESSIONS_DIR = Path(tmp)
            try:
                result = auto_save(
                    history=[{"role": "user", "content": "hello"}],
                    context_store={"mode": "direct"},
                    model_config={"pro": {"model_id": "a/pro", "weight": 5.0}},
                )
                assert result is not None
                assert result.exists()
                data = json.loads(result.read_text())
                assert data["name"] == AUTO_SESSION_NAME
                assert len(data["history"]) == 1
            finally:
                mod.SESSIONS_DIR = old_dir

    def test_get_auto_session_returns_none_when_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            import xenon.repl.session as mod

            old_dir = mod.SESSIONS_DIR
            mod.SESSIONS_DIR = Path(tmp)
            try:
                assert get_auto_session() is None
            finally:
                mod.SESSIONS_DIR = old_dir

    def test_auto_save_never_persists_provider_credentials(self, tmp_path, monkeypatch):
        import xenon.repl.session as mod

        monkeypatch.setattr(mod, "SESSIONS_DIR", tmp_path)
        result = auto_save(
            history=[{"role": "user", "content": "keep this text unchanged"}],
            context_store={"provider": {"access_token": "context-secret"}},
            model_config={
                "pro": {
                    "model_id": "deepseek/pro",
                    "weight": 5.0,
                    "api_key": "provider-secret",
                    "base_url": "https://example.invalid/v1",
                },
            },
            extra={"mcp": {"authorization": "Bearer secret"}},
        )

        assert result is not None
        raw = result.read_text(encoding="utf-8")
        data = json.loads(raw)
        assert data["version"] == "2.1"
        assert "provider-secret" not in raw
        assert "context-secret" not in raw
        assert "Bearer secret" not in raw
        assert "api_key" not in data["model_config"]["pro"]
        assert data["model_config"]["pro"]["model_id"] == "deepseek/pro"
        assert data["history"][0]["content"] == "keep this text unchanged"

    def test_manual_save_also_removes_credentials(self, tmp_path, monkeypatch):
        import xenon.repl.session as mod

        monkeypatch.setattr(mod, "SESSIONS_DIR", tmp_path)
        path = save_session(
            "safe",
            history=[],
            context_store={},
            model_config={"models": {"pro": {"api_key": "must-not-land"}}},
        )

        assert "must-not-land" not in path.read_text(encoding="utf-8")
        assert load_session("safe")["model_config"] == {"models": {"pro": {}}}

    def test_loading_legacy_session_scrubs_file_in_place(self, tmp_path, monkeypatch):
        import xenon.repl.session as mod

        monkeypatch.setattr(mod, "SESSIONS_DIR", tmp_path)
        legacy = tmp_path / "legacy.json"
        legacy.write_text(
            json.dumps(
                {
                    "version": "2.0",
                    "name": "legacy",
                    "history": [{"role": "user", "content": "hello"}],
                    "model_config": {
                        "pro": {"model_id": "a/pro", "api_key": "legacy-secret"},
                    },
                }
            ),
            encoding="utf-8",
        )

        data = load_session("legacy")

        assert data["model_config"]["pro"] == {"model_id": "a/pro"}
        rewritten = legacy.read_text(encoding="utf-8")
        assert "legacy-secret" not in rewritten
        assert "api_key" not in rewritten
        assert_posix_mode(legacy, 0o600)


class TestSessionExpiry:
    def test_expired_session_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            import xenon.repl.session as mod

            old_dir = mod.SESSIONS_DIR
            mod.SESSIONS_DIR = Path(tmp)
            try:
                # 保存一个"过期"的会话
                filepath = Path(tmp) / f"{AUTO_SESSION_NAME}.json"
                old_data = {
                    "saved_at_ts": time.time() - (SESSION_TTL_DAYS + 1) * 86400,
                    "history": [],
                    "context": {},
                    "model_config": {},
                }
                filepath.write_text(json.dumps(old_data))

                assert get_auto_session() is None  # 应已过期
            finally:
                mod.SESSIONS_DIR = old_dir


class TestGetSessionAge:
    def test_recent_session(self):
        data = {"saved_at_ts": time.time() - 60}
        assert "分钟前" in get_session_age(data) or "刚刚" in get_session_age(data)

    def test_old_session(self):
        data = {"saved_at_ts": time.time() - 3600 * 5}
        assert "小时前" in get_session_age(data)


class TestCleanupExpired:
    def test_cleanup_removes_expired(self):
        with tempfile.TemporaryDirectory() as tmp:
            import xenon.repl.session as mod

            old_dir = mod.SESSIONS_DIR
            mod.SESSIONS_DIR = Path(tmp)
            try:
                # 创建过期会话
                old_file = Path(tmp) / f"{AUTO_SESSION_NAME}.json"
                old_file.write_text(
                    json.dumps(
                        {
                            "saved_at_ts": time.time() - 10 * 86400,
                            "history": [],
                        }
                    )
                )
                # 创建新鲜会话
                fresh_file = Path(tmp) / "_auto_fresh.json"
                fresh_file.write_text(
                    json.dumps(
                        {
                            "saved_at_ts": time.time() - 60,
                            "history": [],
                        }
                    )
                )

                deleted = cleanup_expired_sessions()
                assert deleted >= 1
                assert not old_file.exists()  # 应被删除
                assert fresh_file.exists()  # 应保留
            finally:
                mod.SESSIONS_DIR = old_dir


class TestSessionNamePathTraversal:
    """会话名直接拼路径曾允许 ../evil 逃逸出 sessions 目录（写到 ~/.xenon/）。

    修复后 save/load/delete 三个入口统一走 _session_path 校验，
    路径分隔符/.. 分量/空名/首尾空白一律 ValueError。
    """

    import pytest

    @pytest.fixture(autouse=True)
    def _isolate(self, tmp_path, monkeypatch):
        import xenon.repl.session as mod

        monkeypatch.setattr(mod, "SESSIONS_DIR", tmp_path / "sessions")
        self.mod = mod
        self.root = tmp_path

    @pytest.mark.parametrize(
        "name",
        ["../evil", "..\\evil2", "a/b", "..", "/abs/x", " leading", "trailing "],
    )
    def test_save_rejects_traversal_names(self, name):
        import pytest

        with pytest.raises(ValueError, match="会话名"):
            save_session(name, history=[], context_store={}, model_config={})
        # 不得有任何文件写到 sessions 目录之外
        stray = [p for p in self.root.rglob("*.json")]
        assert stray == []

    @pytest.mark.parametrize("name", ["", "   "])
    def test_save_rejects_empty_names(self, name):
        import pytest

        with pytest.raises(ValueError, match="会话名不能为空"):
            save_session(name, history=[], context_store={}, model_config={})

    def test_load_and_delete_reject_traversal(self):
        import pytest

        with pytest.raises(ValueError, match="会话名"):
            load_session("../x")
        with pytest.raises(ValueError, match="会话名"):
            from xenon.repl.session import delete_session

            delete_session("../x")

    def test_normal_and_unicode_names_unaffected(self):
        save_session(
            "t1",
            history=[{"role": "user", "content": "hi"}],
            context_store={},
            model_config={},
        )
        assert load_session("t1")["name"] == "t1"
        save_session("我的会话-01", history=[], context_store={}, model_config={})
        assert load_session("我的会话-01")["name"] == "我的会话-01"


class TestAutoSaveGuard:
    """空会话不覆盖旧自动保存（启动即退不再顶掉上一段对话）。"""

    def test_empty_session_does_not_clobber_previous_autosave(
        self, tmp_path, monkeypatch
    ):
        import xenon.repl.session as mod

        monkeypatch.setattr(mod, "SESSIONS_DIR", tmp_path)
        first = auto_save(
            history=[
                {"role": "user", "content": "调研海能达"},
                {"role": "assistant", "content": "结论是……"},
            ],
            context_store={},
            model_config={},
        )
        assert first is not None
        before = first.read_text(encoding="utf-8")

        # 新会话只有一条用户消息（尚无回复）→ 不得覆盖
        skipped = auto_save(
            history=[{"role": "user", "content": "hello"}],
            context_store={},
            model_config={},
        )
        assert skipped is None
        assert first.read_text(encoding="utf-8") == before

    def test_session_with_reply_still_overwrites(self, tmp_path, monkeypatch):
        import xenon.repl.session as mod

        monkeypatch.setattr(mod, "SESSIONS_DIR", tmp_path)
        auto_save(history=[{"role": "user", "content": "a"}], context_store={}, model_config={})
        # 首轮自动保存：无回复且无旧文件 → 正常写入
        first = auto_save(
            history=[
                {"role": "user", "content": "a"},
                {"role": "assistant", "content": "b"},
            ],
            context_store={},
            model_config={},
        )
        assert first is not None
        data = json.loads(first.read_text(encoding="utf-8"))
        assert len(data["history"]) == 2


class TestModelConfigShapeRoundtrip:
    """H1: 会话 model_config 有两种历史形状，读者必须统一归一化。

    ``/save`` 写注册表形状 ``{"models": {alias: cfg}, "roles": [...]}``，旧版
    自动保存写模型池形状 ``{alias: cfg}``。二者都会落盘，任何读者都不能猜形状；
    否则 /resume 会把 "models" / "roles" 两个包装键当成模型别名，注册出两条
    model_id 为空的垃圾模型，而真正配置的模型被静默丢弃。
    """

    def test_registry_shape_restores_the_real_model_not_the_wrappers(
        self, tmp_path, monkeypatch
    ):
        import xenon.repl.session as mod
        from xenon.repl.model_pool import ModelPool
        from xenon.repl.session import model_config_models

        monkeypatch.setattr(mod, "SESSIONS_DIR", tmp_path)
        path = save_session(
            "h1",
            history=[{"role": "user", "content": "hello"}],
            context_store={},
            model_config={
                "models": {
                    "pro": {
                        "model_id": "deepseek/pro",
                        "weight": 2.0,
                        "max_tokens": 8000,
                    }
                },
                "roles": {"planner": ["pro"]},
            },
        )
        assert path is not None

        loaded = load_session("h1")["model_config"]
        models = model_config_models(loaded)
        assert models == {
            "pro": {"model_id": "deepseek/pro", "weight": 2.0, "max_tokens": 8000}
        }
        # 修复点：归一化后喂给 from_config，池里只有 "pro"，没有 "models"/"roles"
        # 两条 model_id 为空的垃圾条目。
        pool = ModelPool()
        pool.from_config(models)
        entries = {e.alias: e.model_id for e in pool.list_all()}
        assert entries == {"pro": "deepseek/pro"}

    def test_model_config_models_accepts_both_shapes(self):
        from xenon.repl.session import model_config_models

        # 注册表形状 → {alias: cfg}
        assert model_config_models(
            {"models": {"a": {"model_id": "x/a"}}, "roles": {}}
        ) == {"a": {"model_id": "x/a"}}
        # 旧模型池形状 → 原样
        assert model_config_models({"a": {"model_id": "x/a"}}) == {
            "a": {"model_id": "x/a"}
        }
        # 垃圾输入 → 空
        assert model_config_models(None) == {}
        assert model_config_models(["x"]) == {}
        assert model_config_models({"models": "oops"}) == {}

    def test_auto_save_persists_registry_shape(self, tmp_path, monkeypatch):
        """_auto_save_session 必须与 /save 同形状，否则 /load 读不到模型。"""
        import xenon.repl.session as mod
        from xenon.repl.model_registry import ModelRegistry
        from xenon.repl.repl import REPL

        monkeypatch.setattr(mod, "SESSIONS_DIR", tmp_path)
        registry = ModelRegistry()
        registry.add_model("openai/test", "test", weight=1.5, max_tokens=4000)
        registry.assign_role("planner", ["test"])
        repl = REPL(registry=registry, streaming=False)
        repl._auto_save_session(cleanup=False)

        loaded = load_session("_auto")["model_config"]
        assert "models" in loaded and "roles" in loaded
        assert loaded["models"]["test"]["model_id"] == "openai/test"
        assert loaded["roles"] == {"planner": ["test"]}


def test_auto_save_persists_tool_results(tmp_path, monkeypatch):
    """M5: auto-save must persist the tool-result manifest exactly like /save.

    ``_auto``/``auto-*`` is the resume target a user actually hits; before the
    fix ``_auto_save_session`` dropped ``tool_results``, so a resumed model
    forgot what it had already run.  The manifest is the same shape
    ``ContextManager.export_tool_manifest`` / ``record_tool_result`` produce.
    """
    import xenon.repl.session as mod
    from xenon.repl.model_registry import ModelRegistry
    from xenon.repl.repl import REPL

    monkeypatch.setattr(mod, "SESSIONS_DIR", tmp_path)
    registry = ModelRegistry()
    registry.add_model("openai/test", "test", weight=1.5, max_tokens=4000)
    registry.assign_role("planner", ["test"])
    repl = REPL(registry=registry, streaming=False)
    repl.ctx_mgr.record_tool_result(
        result_id="tr_1", tool="read_file", success=True, summary="ok"
    )
    repl._auto_save_session(cleanup=False)

    extra = load_session("_auto")["extra"]
    assert extra["tool_results"] == [
        {
            "result_id": "tr_1",
            "tool": "read_file",
            "success": True,
            "status": "succeeded",
            "summary": "ok",
            "raw_sha256": "",
            "raw_bytes": 0,
        }
    ]


def test_resume_reunifies_the_session_identity(tmp_path, monkeypatch):
    """M8: after resume the three identity holders must agree on one id.

    ``agent_context["_session_id"]`` was restored from the saved context store
    while ``repl._session_id``/``ctx_mgr.session_id`` kept the freshly generated
    id — ``_session_id_of`` then read the old id, the tool-result cache key used
    the new one, and the MCP tool contract cache key diverged from both.
    Resuming continues the *same* conversation, so identity must rejoin.
    """
    import xenon.repl.session as mod
    from xenon.repl.command_groups.session import _cmd_resume
    from xenon.repl.model_registry import ModelRegistry
    from xenon.repl.repl import REPL

    monkeypatch.setattr(mod, "SESSIONS_DIR", tmp_path)

    def make_repl() -> REPL:
        registry = ModelRegistry()
        registry.add_model("openai/test", "test")
        registry.assign_role("planner", ["test"])
        return REPL(registry=registry, streaming=False)

    original = make_repl()
    original.ctx_mgr.add_message("user", "hi")
    original.ctx_mgr.add_message("assistant", "yo")
    old_id = original._session_id
    original._auto_save_session(cleanup=False)

    resumed = make_repl()
    assert resumed._session_id != old_id, "a fresh process starts with a new id"
    result = _cmd_resume(args="_auto", session_state={"_repl": resumed})

    assert "已恢复" in result
    assert resumed._session_id == old_id
    assert resumed.agent_context.get("_session_id") == old_id
    assert resumed.ctx_mgr.session_id == old_id
