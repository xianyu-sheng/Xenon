"""Session operations (R1-4: extracted from repl.py).

Bare-continuation resolution, auto-compaction, rewind and artifact listing,
session-file tracking. Mixed into REPL as ``SessionOpsMixin``.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

# 与 repl.py 共用同一 console 实例：由 repl.py 回填。
class _ConsoleProxy:
    """动态转发到 repl.console：测试 monkeypatch repl.console 时同步生效。"""

    def __getattr__(self, name):
        from xenon.repl.repl import console

        return getattr(console, name)

    def __enter__(self):
        from xenon.repl.repl import console

        return console.__enter__()

    def __exit__(self, *exc):
        from xenon.repl.repl import console

        return console.__exit__(*exc)


console: Any = _ConsoleProxy()


class SessionOpsMixin:
    def _track_session_files(self, panel) -> None:
        """从 ThinkingPanel 中提取文件路径，更新 ContextManager 工作记忆。"""
        import os as _os

        created: list[str] = []
        modified: list[str] = []

        for step in panel.steps:
            if not step.action:
                continue
            action = step.action
            ai = step.action_input if isinstance(step.action_input, dict) else {}

            # 提取 file_path / file_paths / path / target_directory
            paths: list[str] = []
            for key in ("file_path", "file_paths", "path", "target_directory"):
                val = ai.get(key)
                if isinstance(val, str):
                    paths.append(val)
                elif isinstance(val, list):
                    paths.extend([str(v) for v in val if isinstance(v, str)])

            # 特殊处理 batch_write: files 是 [{path: ..., content: ...}, ...]
            if action == "batch_write" and "files" in ai:
                files = ai["files"]
                if isinstance(files, list):
                    for f in files:
                        if isinstance(f, dict) and "path" in f:
                            paths.append(str(f["path"]))

            # kernel receipts carry created_paths separately from paths.  Use
            # the explicit fact for created files; legacy tools may omit it.
            created_hint: set[str] = set()
            raw_created = ai.get("created_paths")
            if isinstance(raw_created, str):
                raw_created = [raw_created]
            if isinstance(raw_created, list):
                for item in raw_created:
                    if isinstance(item, str) and item:
                        created_hint.add(
                            item if _os.path.isabs(item) else _os.path.abspath(item)
                        )
            for item in created_hint:
                if item not in paths:
                    paths.append(item)

            # PostToolUse hook：exit 2 的 stderr 回传给用户/模型。
            if self._hook_runner is not None:
                try:
                    outcome = self._hook_runner.run(
                        "PostToolUse",
                        str(action),
                        dict(ai),
                        extra={
                            "success": not step.is_error,
                            "observation": str(
                                getattr(step, "observation", "") or ""
                            )[:200],
                        },
                    )
                    if outcome is not None and outcome.message:
                        console.print(
                            f"[dim]· hook 反馈: {outcome.message[:200]}[/dim]"
                        )
                except Exception:  # noqa: BLE001
                    pass

            if step.is_error or not paths:
                continue

            for p in paths:
                # 标准化为绝对路径
                abs_path = p if _os.path.isabs(p) else _os.path.abspath(p)

                if action in self._FILE_CREATE_TOOLS or abs_path in created_hint:
                    if abs_path not in created:
                        created.append(abs_path)
                    if abs_path in modified:
                        modified.remove(abs_path)
                elif action in self._FILE_MODIFY_TOOLS:
                    if abs_path not in modified:
                        modified.append(abs_path)

        if created or modified:
            # 合并到工作记忆中（保留历史记录）
            prev = self.ctx_mgr.get_working_memory()
            all_created = list(prev.get("session_created_files", []))
            all_modified = list(prev.get("session_modified_files", []))

            for p in created:
                if p not in all_created:
                    all_created.append(p)
                if p in all_modified:
                    all_modified.remove(p)
            for p in modified:
                if p not in all_modified:
                    all_modified.append(p)

            self.ctx_mgr.update_working_memory("session_created_files", all_created)
            self.ctx_mgr.update_working_memory("session_modified_files", all_modified)

            # 同时跟踪最近一次操作的关键目录
            dirs = set()
            for p in created:
                d = _os.path.dirname(p)
                if d:
                    dirs.add(d)
            if dirs:
                prev_dirs = list(prev.get("session_active_dirs", []))
                for d in dirs:
                    if d not in prev_dirs:
                        prev_dirs.insert(0, d)  # 最近的在前
                self.ctx_mgr.update_working_memory("session_active_dirs", prev_dirs[:5])


    def _resolve_bare_continuation(self, user_input: str) -> tuple[str | None, str]:
        """裸“继续”的确定性判定：kernel ledger 可续接标记（A3 的 INTERRUPT）。"""

        from xenon.repl.kernel_evidence import (
            current_kernel_evidence,
            resume_prompt_for_kernel,
        )

        # Kernel 回合的「可续接」标记在账本（A3 的 INTERRUPT），不再依赖树。
        evidence = current_kernel_evidence(self)
        if evidence is not None:
            resumed = resume_prompt_for_kernel(evidence)
            if resumed is not None:
                return None, resumed + user_input

        return (
            "· 没有可继续的未完成任务。请直接说明你想让我继续做什么。",
            user_input,
        )


    def _auto_compact(self) -> bool:
        """确定性回合归档替代 LLM 摘要压缩（只读 kernel ledger）。

        归档读同一份账本：目标/结果/状态/产物/测试/提交/推送从 ``project_task_state``
        投影，零 LLM 调用。保留确定性归档这一设计，数据源只有 ledger（双轨收口后
        session 事件日志已退役）。
        """

        try:
            ledger = getattr(self, "_last_kernel_ledger", None)
            if ledger is None:
                return False
            from xenon.kernel.session_history import (
                build_turn_archives as build_ledger_archives,
            )
            from xenon.kernel.session_history import (
                render_archive_block as render_ledger_block,
            )
            from xenon.repl.runtime_adapter import _session_id_of

            archives = build_ledger_archives(
                ledger,
                workspace=str(self._workspace_root()),
                session_id=_session_id_of(self, None),
            )
            block = render_ledger_block(archives)
            if not block:
                return False
            self.ctx_mgr.compact(summary=block)
            return True
        except Exception:  # noqa: BLE001 — 压缩失败不能阻断回合
            logger.debug("自动压缩失败（已忽略）", exc_info=True)
            return False


    def _rewind_to_turn(self, n: int) -> tuple[bool, list[str]]:
        """截断上下文到第 n 个用户回合；返回其后的文件产物清单。"""

        history = list(getattr(self.ctx_mgr, "history", []))
        user_turns = [t for t in history if getattr(t, "role", "") == "user"]
        if n < 1 or n > len(user_turns):
            return False, []
        target = user_turns[n - 1]
        kept = history[: history.index(target) + 1]
        self.ctx_mgr.clear()
        for turn in kept:
            self.ctx_mgr.add_message(
                str(getattr(turn, "role", "user")),
                str(getattr(turn, "content", "")),
                model_used=getattr(turn, "model_used", None),
                node_id=getattr(turn, "node_id", None),
                metadata=getattr(turn, "metadata", {}) or {},
                task_tier=int(getattr(turn, "task_tier", 3) or 3),
                turn_type=getattr(turn, "turn_type", "general") or "general",
                semantic_group_id=getattr(turn, "semantic_group_id", None),
            )
        self._pending_action = None
        # 回退是一个授权边界：此前记住的回答属于被回退掉的那段历史。
        self._grant_book.clear()
        return True, self._artifacts_since_turn(n)


    def _artifacts_since_turn(self, n: int) -> list[str]:
        """第 n 个用户回合之后的成功产物（只读 kernel ledger）。"""

        ledger = getattr(self, "_last_kernel_ledger", None)
        if ledger is None:
            return []
        from xenon.kernel.session_history import artifacts_after_turn
        from xenon.repl.runtime_adapter import _session_id_of

        return artifacts_after_turn(
            ledger,
            workspace=str(self._workspace_root()),
            session_id=_session_id_of(self, None),
            turn=n,
        )

