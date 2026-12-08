"""断路器错误分类回归测试。

Bug 背景（模拟调用实测复现）：ToolExecutor 的 except 分支对一切异常
无条件 breaker.record_failure()，LLM 连续 3 次构造非法参数
（如 read_file 缺 file_path）后断路器开启，后续参数完全合法的调用
也被「连败熔断」拒绝——断路器本应度量工具自身故障（超时/网络/限流），
却惩罚了调用方（LLM）的错误。

修复：终端错误（is_terminal_error：参数缺失/文件不存在/安全拦截等）
不再计入断路器；仅瞬时故障计入。
"""

from __future__ import annotations

import logging

import pytest

from xenon.engine.context import AgentContext
from xenon.nodes.tool_executor import ToolExecutor, is_terminal_error


@pytest.fixture(autouse=True)
def _quiet():
    logging.disable(logging.CRITICAL)
    yield
    logging.disable(logging.NOTSET)


def _ctx(ws: str) -> AgentContext:
    ctx = AgentContext()
    ctx.set("workspace_root", ws)
    return ctx


class TestTerminalErrorClassification:
    @pytest.mark.parametrize(
        "err",
        [
            "[exec_read_file] read_file 需要 file_path",
            "clean_imports 需要 file_path 参数",
            "路径越界: /etc/hostname 不在允许的目录 /tmp 下",
            "危险命令被拦截: 匹配到禁止模式",
            "文件不存在: /x/y.py",
            "ValueError: 非法参数",
            # 编辑/写入的确定性内容错误——重试同样参数必然再失败，属终端。
            "未找到匹配文本",
            "找到 2 处匹配，请提供更多上下文",
            "批量编辑预检失败，未修改任何文件",
            "批量写入预检失败，未修改任何文件",
            "编辑未产生任何变化：new_text 与 old_text 内容相同",
            "缺少 file_path 或 old_text",
            "old_text 和 new_text 必须是字符串",
        ],
    )
    def test_caller_faults_are_terminal(self, err):
        assert is_terminal_error(err) is True

    def test_edit_error_stays_terminal_despite_transient_words_in_snippet(self):
        # The nearby-context hint lives in a separate `hint` field, so the
        # classified `error` stays clean.  A source snippet that happens to
        # contain "timeout"/"connection" must never reach the classifier.
        clean = "未找到匹配文本"
        assert is_terminal_error(clean) is True
        # Contrast: if the hint were glued into `error`, the transient words win.
        assert is_terminal_error(clean + " … timeout connection retry …") is False

    @pytest.mark.parametrize(
        "err",
        [
            "Connection reset by peer",
            "timeout after 30s",
            "429 rate limit exceeded",
            "broken pipe",
        ],
    )
    def test_tool_faults_are_transient(self, err):
        assert is_terminal_error(err) is False


class TestBreakerNotTrippedByCallerFaults:
    def test_param_errors_do_not_trip_breaker(self, tmp_path):
        (tmp_path / "real.txt").write_text("data")
        ctx = _ctx(str(tmp_path))
        ex = ToolExecutor()
        for _ in range(5):  # 远超默认熔断阈值 3
            ex.execute("read_file", {}, ctx)
        ok = ex.execute("read_file", {"file_path": str(tmp_path / "real.txt")}, ctx)
        assert "data" in ok.observation
        assert "断路器" not in ok.observation

    def test_security_denials_do_not_trip_breaker(self, tmp_path):
        (tmp_path / "real.txt").write_text("data")
        ctx = _ctx(str(tmp_path))
        ex = ToolExecutor()
        for _ in range(4):
            ex.execute("read_file", {"file_path": "/etc/hostname"}, ctx)
        ok = ex.execute("read_file", {"file_path": str(tmp_path / "real.txt")}, ctx)
        assert "data" in ok.observation

    def test_file_not_found_does_not_trip_breaker(self, tmp_path):
        (tmp_path / "real.txt").write_text("data")
        ctx = _ctx(str(tmp_path))
        ex = ToolExecutor()
        for i in range(4):
            ex.execute("read_file", {"file_path": str(tmp_path / f"ghost{i}.txt")}, ctx)
        ok = ex.execute("read_file", {"file_path": str(tmp_path / "real.txt")}, ctx)
        assert "data" in ok.observation


class _WsRuntime:
    command_prefix = ()
    command_prelude = ""

    def __init__(self, root):
        self.workspace_root = str(root)

    def translate_path(self, path):
        return path


class TestBreakerNotTrippedByFailingTests:
    def test_failing_tests_do_not_trip_breaker(self, tmp_path):
        """#462: a failing test is a *result*, not a tool fault.

        pytest ran to completion and the assertions failed; counting that as a
        tool fault opened the breaker after three failures and refused every
        later ``test`` call, so the model kept editing but could never verify
        (10+ ``apply_patch`` calls in a real run, all unable to re-run tests).
        """
        (tmp_path / "test_bad.py").write_text(
            "def test_bad():\n    assert 1 == 2\n", encoding="utf-8"
        )
        ctx = _ctx(str(tmp_path))
        ex = ToolExecutor(runtime=_WsRuntime(tmp_path))
        for _ in range(5):  # 远超默认熔断阈值 3
            res = ex.execute(
                "test",
                {"test_paths": ["test_bad.py"], "test_args": ["-q"]},
                ctx,
            )
            assert "断路器" not in res.observation

    def test_failing_tests_are_not_retried(self, tmp_path, monkeypatch):
        """A deterministically failing test is not a transient error: re-running
        it inside one call just burns time before the model sees the failure."""
        import subprocess

        import xenon.nodes.tool_families.test_tools as tt

        (tmp_path / "test_bad.py").write_text(
            "def test_bad():\n    assert 1 == 2\n", encoding="utf-8"
        )
        ctx = _ctx(str(tmp_path))
        ex = ToolExecutor(runtime=_WsRuntime(tmp_path), retry_attempts=3)
        runs: list[list[str]] = []

        original = subprocess.run

        def spy(*args, **kwargs):
            runs.append(list(args[0]))
            return original(*args, **kwargs)

        monkeypatch.setattr(tt.subprocess, "run", spy)
        ex.execute(
            "test",
            {"test_paths": ["test_bad.py"], "test_args": ["-q"]},
            ctx,
        )
        pytest_runs = [
            argv for argv in runs if "-m" in argv and "pytest" in argv
        ]
        assert len(pytest_runs) == 1
