"""Transactional file mutation tools."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

from xenon.engine.context import AgentContext
from xenon.utils.atomic_write import (
    WriteConflictError,
    atomic_write_bytes,
    atomic_write_text,
    check_baseline,
)

logger = logging.getLogger(__name__)

MAX_WRITE_SIZE = 10 * 1024 * 1024
MAX_VERIFY_SIZE = 1 * 1024 * 1024


# Model shorthand for omitted source is not a whole-file replacement.
# Only recognize standalone comments, never a bare ellipsis or a string.
_OMISSION = re.compile(
    r"(?:#|//|/\*|<!--)\s*(?:(?:\.{3}|…)\s*)?"
    r"(?:(?:other|remaining|existing|rest of(?: the)?)\s+(?:lines|content|code)"
    r"(?:\s+(?:unchanged|omitted|here))?|(?:其余|其他|剩余)(?:代码|内容)(?:不变|省略)?)"
    r"\s*(?:(?:\.{3}|…)\s*)?(?:\*/|-->)?",
    re.IGNORECASE,
)
_INCOMPLETE = (
    "整文件写入预检失败：发现省略内容的占位注释，未修改任何文件。"
    "请读取原文件，使用 edits 的 file_path、old_text 和 new_text 精确替换。"
)


def _incomplete_replacement(
    snapshot: tuple[bytes, int] | None, content: str, encoding: str
) -> bool:
    if not snapshot or not snapshot[0]:
        return False
    markers = {
        line.strip() for line in content.splitlines() if _OMISSION.fullmatch(line.strip())
    }
    if not markers:
        return False
    original = snapshot[0].decode(encoding, errors="replace")
    if not markers.difference(line.strip() for line in original.splitlines()):
        return False
    # A heading appended to an intact document cannot have dropped source.
    return original not in content


def _normalize_ws(text: str) -> str:
    """归一化空白：连续空白（含换行）→ 单个空格，用于模糊匹配。"""
    return re.sub(r"\s+", " ", text).strip()


def _normalized_match(content: str, old_text: str) -> str | None:
    """空白归一化后查找 old_text 的唯一匹配，返回文件中的实际文本。

    LLM 生成的 old_text 常因缩进/换行/行尾空白与文件内容有细微差异，
    精确匹配失败。这里把 old_text 按空白分词，用 ``\\s+`` 连接后做正则
    搜索，等效于「空白不敏感」匹配。若唯一匹配，返回文件中的原始文本
    （保留原格式），用于精确替换。若 0 或 2+ 匹配，返回 None 让调用方
    继续报错。
    """
    tokens = re.split(r"\s+", old_text.strip())
    if not tokens:
        return None
    # 每个 token 独立转义，然后以 \s+ 连接 —— 空白（含换行/缩进）完全灵活。
    pattern = r"\s+".join(re.escape(t) for t in tokens)
    matches = list(re.finditer(pattern, content))
    if len(matches) != 1:
        return None
    m = matches[0]
    # 向前包含匹配起点前的行内缩进（空格/tab），使替换不破坏代码格式。
    # 不含换行：多行 old_text 的跨行空白已由 \s+ 吞入匹配本身。
    start = m.start()
    while start > 0 and content[start - 1] in " \t":
        start -= 1
    return content[start : m.end()]


def _nearby_context(content: str, old_text: str) -> str:
    """未找到匹配时，返回与 old_text 最相似片段的附近上下文，帮助 LLM 修正。"""
    import difflib

    norm_old = _normalize_ws(old_text)
    if not norm_old:
        return ""
    # 以行为单位找最相似的片段
    lines = content.splitlines()
    best_score = -1.0
    best_idx = 0
    # 滑动窗口：取归一化后的行组与 old_text 比较
    window = max(1, len(norm_old) // 40)  # 粗略估计行数
    for i in range(len(lines) - window + 1):
        chunk = _normalize_ws("\n".join(lines[i : i + window]))
        score = difflib.SequenceMatcher(None, chunk, norm_old).ratio()
        if score > best_score:
            best_score = score
            best_idx = i
    lo = max(0, best_idx - 2)
    hi = min(len(lines), best_idx + window + 2)
    snippet = "\n".join(lines[lo:hi])
    return (
        f"。\n文件中最接近的片段（行 {lo + 1}-{hi}，相似度 "
        f"{best_score:.0%}）：\n```\n{snippet[:400]}\n```\n"
        "请核对实际内容后重新生成 old_text（注意缩进与换行）。"
    )


def _resolve_edit(
    content: str, old_text: str, new_text: str
) -> tuple[str | None, str | None, str]:
    """Apply one exact edit with the LLM-friendly fallbacks shared by every
    edit path (``edit_file`` and ``batch_edit``/``apply_patch``).

    Returns ``(new_content, None, "")`` on success, or ``(None, error, hint)``
    on failure.  ``error`` is the *clean* classification-safe message (it never
    embeds a file snippet, so the caller's terminal/retry classifier can regex
    it without tripping over source text); ``hint`` is the optional
    nearby-context snippet the model sees to fix its ``old_text``.  Matching:
    exact first, then whitespace-insensitive ``_normalized_match`` (an LLM
    ``old_text`` often differs from the file only by indentation / newlines /
    trailing whitespace), then a nearby-context hint, and finally a no-op guard
    so a ``new_text`` equal to ``old_text`` is reported instead of silently
    producing an empty diff.
    """
    # Match LF model snippets in a CRLF file without rewriting untouched lines.
    if "\r\n" in content and content.count("\r\n") == content.count("\n"):
        old_text = old_text.replace("\r\n", "\n").replace("\n", "\r\n")
        new_text = new_text.replace("\r\n", "\n").replace("\n", "\r\n")
    count = content.count(old_text)
    if count == 0:
        # v0.8.3: LLM 生成的 old_text 常因缩进/换行/空白与文件实际内容有
        # 细微差异导致精确匹配失败，归一化空白后重试。
        normalized_hit = _normalized_match(content, old_text)
        if normalized_hit is None:
            return None, "未找到匹配文本", _nearby_context(content, old_text)
        # 归一化匹配成功：用实际内容作为替换目标，保留原格式
        # When the request keeps indentation unchanged, keep the file's
        # actual prefix, including tabs. Only adjust one-line fallback edits.
        if "\n" not in old_text + normalized_hit + new_text and new_text.strip():
            def indent(text: str) -> str:
                return text[:len(text) - len(text.lstrip(" \t"))]

            if indent(old_text) == indent(new_text):
                new_text = indent(normalized_hit) + new_text.lstrip(" \t")
        old_text = normalized_hit
        count = content.count(old_text)
    if count > 1:
        return None, f"找到 {count} 处匹配，请提供更多上下文", ""
    new_content = content.replace(old_text, new_text, 1)
    # v0.8.3: 编辑无变化检测 —— new_text 与 old_text 相同（或归一化匹配吞掉
    # 缩进后替换等价）时 edit 报告成功但工作区 git diff 为空 → patch 丢失。
    # 视为失败让补救/验证循环接管，而不是静默产出空补丁。
    if new_content == content:
        return None, (
            "编辑未产生任何变化：new_text 与 old_text 内容相同"
            "（或替换结果与原文等价）。请重新生成真正修改内容的 new_text。"
        ), ""
    return new_content, None, ""


class FileMutationToolsMixin:
    """Write, edit and batch-mutate files with rollback guarantees."""

    @staticmethod
    def _snapshot_path(path: Path) -> tuple[bytes, int] | None:
        """Capture exact file bytes and permissions for transactional rollback."""
        if not path.exists():
            return None
        if not path.is_file():
            raise IsADirectoryError(f"目标不是普通文件: {path}")
        return path.read_bytes(), path.stat().st_mode & 0o7777

    def _rollback_paths(
        self,
        paths: dict[Path, bytes],
        snapshots: dict[Path, tuple[bytes, int] | None],
    ) -> dict[str, Any]:
        """Restore in reverse order. Recheck failed restores against their snapshots."""
        changed: list[str] = []
        created: list[str] = []
        unknown: list[str] = []
        errors: list[str] = []
        conflicts: list[str] = []
        for path in reversed(paths):
            snapshot = snapshots[path]
            try:
                if snapshot is None:
                    check_baseline(path, paths[path])
                    path.unlink()
                else:
                    content, mode = snapshot
                    atomic_write_bytes(path, content, mode=mode, expected=paths[path])
            except Exception as exc:  # noqa: BLE001 - report every rollback error
                if isinstance(exc, WriteConflictError):
                    conflicts.append(str(path))
                errors.append(f"{path}: {exc}")
                try:
                    current = self._snapshot_path(path)
                except OSError as read_error:
                    unknown.append(str(path))
                    errors.append(f"{path}: 回滚后复查失败: {read_error}")
                    continue
                if current != snapshot:
                    changed.append(str(path))
                    if snapshot is None:
                        created.append(str(path))
        report: dict[str, Any] = {
            "rolled_back": not errors,
            "rollback_errors": errors,
            "changed_paths": changed,
            "created_paths": created,
        }
        if conflicts:
            report["conflict_paths"] = conflicts
        if unknown:
            report["unverified_paths"] = unknown
        if changed or not unknown:
            report["changed"] = bool(changed)
        return report

    def _batch_failure(
        self,
        action: str,
        error: Exception,
        results: list[dict[str, Any]],
        written: dict[Path, bytes],
        snapshots: dict[Path, tuple[bytes, int] | None],
    ) -> dict[str, Any]:
        report = self._rollback_paths(written, snapshots)
        state = "已回滚" if report["rolled_back"] else "回滚发生错误"
        for result in results:
            result.update(success=False, error=f"事务执行失败，{state}")
        label = "批量写入" if action == "batch_write" else "批量编辑"
        return {
            "action_type": action,
            "total": len(results),
            "success_count": 0,
            "success": False,
            "error": f"{label}失败: {error}，{state}",
            "results": results,
            **report,
        }

    def _write_file(self, context: AgentContext) -> dict[str, Any]:
        """将内容写入文件。"""
        file_path = self._resolve_template(self.file_path or "", context)
        content = self._resolve_template(self.content or "", context)
        if not file_path:
            raise ValueError(f"[{self.id}] write_file 需要 file_path")
        if not content and self.output_slot:
            content = context.get(self.output_slot, "")

        path = self._validate_path(file_path, for_write=True)
        content_bytes = len(content.encode(self.encoding))
        if content_bytes > MAX_WRITE_SIZE:
            return {
                "action_type": "write_file",
                "file_path": str(path),
                "bytes_written": 0,
                "success": False,
                "error": f"写入内容过大: {content_bytes} 字节，上限 {MAX_WRITE_SIZE} 字节",
            }
        path.parent.mkdir(parents=True, exist_ok=True)
        logger.info("[%s] %s文件: %s", self.id, "追加" if self.append else "写入", path)

        snapshot = self._snapshot_path(path)
        if not self.append and _incomplete_replacement(snapshot, content, self.encoding):
            return {
                "action_type": "write_file", "file_path": str(path),
                "bytes_written": 0, "success": False, "error": _INCOMPLETE,
            }
        if self.append and snapshot is not None:
            final_content = snapshot[0].decode(self.encoding) + content
        else:
            final_content = content
        try:
            atomic_write_text(
                path,
                final_content,
                backup=snapshot is not None,
                expected=snapshot[0] if snapshot else None,
                encoding=self.encoding,
            )
        except Exception as exc:  # noqa: BLE001 - convert to tool result
            return {
                "action_type": "write_file",
                "file_path": str(path),
                "bytes_written": 0,
                "success": False,
                "error": f"原子写入失败: {exc}",
            }

        verify_error = self._verify_write(path, content, self.append)
        if verify_error:
            logger.error("[%s] 写入验证失败: %s", self.id, verify_error)
            return {
                "action_type": "write_file",
                "file_path": str(path),
                "bytes_written": 0,
                "success": False,
                "error": verify_error,
                **self._rollback_paths({path: final_content.encode(self.encoding)}, {path: snapshot}),
            }

        changed = snapshot is None or snapshot[0] != final_content.encode(self.encoding)
        result = {
            "action_type": "write_file",
            "file_path": str(path),
            "bytes_written": len(content.encode(self.encoding)),
            "append": self.append,
            "success": True,
            "changed": changed,
            "changed_paths": [str(path)] if changed else [],
        }
        self._write_output(context, str(path))
        return result

    def _verify_write(
        self,
        path: Path,
        expected_content: str,
        is_append: bool,
    ) -> str | None:
        """验证文件写入是否成功。返回错误信息，成功返回 None。"""
        if not path.exists():
            return f"文件写入后验证失败: {path} 不存在"
        if not path.is_file():
            return f"写入验证失败: {path} 不是文件"
        try:
            file_size = path.stat().st_size
        except OSError:
            return "写入验证失败: 无法获取文件大小"
        if file_size > MAX_VERIFY_SIZE:
            logger.info("文件 %s 大小 %s 字节，跳过内容回读验证", path, file_size)
            return None
        try:
            actual = path.read_bytes().decode(self.encoding)
        except UnicodeDecodeError:
            logger.info("文件 %s 为二进制格式，跳过内容验证", path)
            return None
        except Exception as exc:  # noqa: BLE001 - convert to validation text
            return f"写入后读取验证失败: {exc}"

        if is_append:
            if not actual.endswith(expected_content) and expected_content not in actual:
                return "追加验证失败: 写入的内容未在文件中找到"
        elif actual != expected_content:
            return (
                f"内容验证失败: 期望 {len(expected_content)} 字符, "
                f"实际 {len(actual)} 字符"
            )
        return None

    def _edit_file(self, context: AgentContext) -> dict[str, Any]:
        """精确文本替换编辑文件。"""
        file_path = self._resolve_template(self.file_path or "", context)
        old_text = self._resolve_template(self.old_text, context)
        new_text = self._resolve_template(self.new_text, context)
        if not file_path:
            raise ValueError(f"[{self.id}] edit_file 需要 file_path")
        if not old_text:
            raise ValueError(f"[{self.id}] edit_file 需要 old_text")

        path = self._validate_path(file_path, for_write=True)
        snapshot = self._snapshot_path(path)
        if snapshot is None:
            return {"error": f"文件不存在: {path}", "success": False}
        content = snapshot[0].decode(self.encoding)
        new_content, edit_error, edit_hint = _resolve_edit(content, old_text, new_text)
        if edit_error is not None:
            return {"error": edit_error, "hint": edit_hint, "success": False}
        try:
            atomic_write_text(
                path, new_content, backup=True, encoding=self.encoding, expected=snapshot[0]
            )
        except Exception as exc:  # noqa: BLE001 - convert to tool result
            return {
                "file": str(path),
                "replacements": 0,
                "success": False,
                "error": f"原子编辑失败: {exc}",
            }
        try:
            actual = path.read_bytes().decode(self.encoding)
            if actual != new_content:
                return {
                    "file": str(path),
                    "replacements": 0,
                    "success": False,
                    "error": "编辑验证失败: 文件内容与预期不一致",
                    **self._rollback_paths({path: new_content.encode(self.encoding)}, {path: snapshot}),
                }
        except Exception as exc:  # noqa: BLE001 - rollback and report
            return {
                "file": str(path),
                "replacements": 0,
                "success": False,
                "error": f"编辑后验证读取失败: {exc}",
                **self._rollback_paths({path: new_content.encode(self.encoding)}, {path: snapshot}),
            }

        result = {"file": str(path), "replacements": 1, "success": True}
        self._write_output(context, str(path))
        return result

    def _create_directory(self, context: AgentContext) -> dict[str, Any]:
        """创建目录（含所有父目录）。"""
        dir_path = self._resolve_template(self.file_path or "", context)
        if not dir_path:
            dir_path = self._resolve_template(self.action, context)
        if not dir_path:
            raise ValueError(f"[{self.id}] create_directory 需要 file_path")
        path = self._validate_path(dir_path, for_write=True)
        logger.info("[%s] 创建目录: %s", self.id, path)
        try:
            path.mkdir(parents=True, exist_ok=True)
            if not path.exists() or not path.is_dir():
                return {
                    "action_type": "create_directory",
                    "path": str(path),
                    "success": False,
                    "error": f"目录创建后验证失败: {path} 不存在或不是目录",
                }
            result = {
                "action_type": "create_directory",
                "path": str(path),
                "success": True,
            }
            self._write_output(context, str(path))
            return result
        except Exception as exc:  # noqa: BLE001 - convert to tool result
            return {
                "action_type": "create_directory",
                "path": str(path),
                "success": False,
                "error": f"目录创建失败: {exc}",
            }

    def _batch_write(self, context: AgentContext) -> dict[str, Any]:
        """Atomically write a group of files with all-or-nothing rollback."""
        if not self.files:
            return {
                "action_type": "batch_write",
                "success": False,
                "error": 'batch_write 需要 files 参数，格式: [{"path": "...", "content": "..."}]',
            }

        prepared: list[tuple[int, Path, str, int]] = []
        results: list[dict[str, Any]] = []
        snapshots: dict[Path, tuple[bytes, int] | None] = {}
        rejected_paths: set[str] = set()
        for i, file_spec in enumerate(self.files):
            error = ""
            path: Path | None = None
            content = ""
            content_bytes = 0
            if not isinstance(file_spec, dict):
                error = "文件描述必须是对象"
            else:
                path_str = file_spec.get("path") or file_spec.get("file_path", "")
                content = file_spec.get("content")
                if not path_str:
                    error = "缺少 path"
                elif not isinstance(content, str):
                    error = "content 必须是字符串"
                else:
                    try:
                        path = self._validate_path(str(path_str), for_write=True)
                        content_bytes = len(content.encode(self.encoding))
                        if path in snapshots:
                            error = f"同一事务中路径重复: {path}"
                        elif content_bytes > MAX_WRITE_SIZE:
                            error = f"内容过大: {content_bytes} 字节"
                        else:
                            snapshots[path] = self._snapshot_path(path)
                            if _incomplete_replacement(snapshots[path], content, self.encoding):
                                error = _INCOMPLETE
                    except Exception as exc:  # noqa: BLE001 - aggregate validation
                        error = str(exc)
            if error and path is not None:
                rejected_paths.add(str(path))
            if error or path is None:
                results.append(
                    {
                        "index": i,
                        "path": str(path) if path else "",
                        "success": False,
                        "error": error or "无效路径",
                    }
                )
            else:
                prepared.append((i, path, content, content_bytes))
                results.append(
                    {
                        "index": i,
                        "path": str(path),
                        "success": False,
                        "error": "事务尚未提交",
                    }
                )

        if len(prepared) != len(self.files):
            for result in results:
                if result.get("error") == "事务尚未提交":
                    result["error"] = "事务包含无效操作，已整体取消"
            return {
                "action_type": "batch_write",
                "total": len(self.files),
                "success_count": 0,
                "success": False,
                "preflight_failures": sorted(rejected_paths),
                "rolled_back": False,
                "error": (
                    _INCOMPLETE if any(row["error"] == _INCOMPLETE for row in results)
                    else "批量写入预检失败，未修改任何文件"
                ),
                "results": results,
            }

        written_paths: dict[Path, bytes] = {}
        try:
            for i, path, content, content_bytes in prepared:
                path.parent.mkdir(parents=True, exist_ok=True)
                baseline = snapshots[path]
                atomic_write_text(
                    path, content, encoding=self.encoding, expected=baseline[0] if baseline else None
                )
                written_paths[path] = content.encode(self.encoding)
                verify_error = self._verify_write(path, content, False)
                if verify_error:
                    raise OSError(verify_error)
                results[i] = {
                    "index": i,
                    "path": str(path),
                    "success": True,
                    "bytes": content_bytes,
                }
        except Exception as exc:  # noqa: BLE001 - rollback and report
            return self._batch_failure(
                "batch_write", exc, results, written_paths, snapshots
            )
        changed_paths = [
            str(path)
            for _, path, content, _ in prepared
            if snapshots.get(path) is None
            or snapshots[path][0] != content.encode(self.encoding)
        ]
        return {
            "action_type": "batch_write",
            "total": len(self.files),
            "success_count": len(prepared),
            "success": True,
            "changed": bool(changed_paths),
            "changed_paths": changed_paths,
            "results": results,
        }

    def _batch_edit(self, context: AgentContext) -> dict[str, Any]:
        """Apply a group of exact edits as one transactional operation."""
        if not self.edits:
            return {
                "action_type": "batch_edit",
                "success": False,
                "error": 'batch_edit 需要 edits 参数，格式: [{"file_path": "...", "old_text": "...", "new_text": "..."}]',
            }

        results: list[dict[str, Any]] = []
        staged_content: dict[Path, str] = {}
        snapshots: dict[Path, tuple[bytes, int] | None] = {}
        path_order: list[Path] = []
        rejected_paths: set[str] = set()
        for i, edit_spec in enumerate(self.edits):
            error = ""
            path: Path | None = None
            if not isinstance(edit_spec, dict):
                error = "编辑描述必须是对象"
                old_text = ""
                new_text = ""
                file_path = ""
            else:
                file_path = edit_spec.get("file_path", "")
                old_text = edit_spec.get("old_text", "")
                new_text = edit_spec.get("new_text")
                if not file_path or not old_text:
                    error = "缺少 file_path 或 old_text"
                elif not isinstance(old_text, str) or not isinstance(new_text, str):
                    error = "old_text 和 new_text 必须是字符串"

            if not error:
                try:
                    path = self._validate_path(str(file_path), for_write=True)
                    if path not in snapshots:
                        snapshots[path] = self._snapshot_path(path)
                    snapshot = snapshots[path]
                    if snapshot is None:
                        error = f"文件不存在: {path}"
                    else:
                        if path not in staged_content:
                            staged_content[path] = snapshot[0].decode(self.encoding)
                            path_order.append(path)
                        new_content, edit_error, edit_hint = _resolve_edit(
                            staged_content[path], old_text, new_text
                        )
                        if edit_error is not None:
                            # Per-edit error is model-facing only; append the
                            # nearby-context hint here so the model sees it via
                            # the mutation view, while the top-level `error`
                            # stays clean for the terminal/retry classifier.
                            error = edit_error + edit_hint
                        else:
                            staged_content[path] = new_content
                except Exception as exc:  # noqa: BLE001 - aggregate validation
                    error = f"编辑预检异常: {exc}"
            if error and path is not None:
                rejected_paths.add(str(path))
            results.append(
                {
                    "index": i,
                    "file": str(path) if path else str(file_path),
                    "success": False,
                    "error": error or "事务尚未提交",
                }
            )

        if any(result["error"] != "事务尚未提交" for result in results):
            for result in results:
                if result["error"] == "事务尚未提交":
                    result["error"] = "事务包含无效操作，已整体取消"
            return {
                "action_type": "batch_edit",
                "total": len(self.edits),
                "success_count": 0,
                "success": False,
                "preflight_failures": sorted(rejected_paths),
                "rolled_back": False,
                "error": "批量编辑预检失败，未修改任何文件",
                "results": results,
            }

        written_paths: dict[Path, bytes] = {}
        try:
            for path in path_order:
                atomic_write_text(
                    path,
                    staged_content[path],
                    expected=snapshots[path][0],
                    encoding=self.encoding,
                )
                written_paths[path] = staged_content[path].encode(self.encoding)
                verify_error = self._verify_write(path, staged_content[path], False)
                if verify_error:
                    raise OSError(verify_error)
        except Exception as exc:  # noqa: BLE001 - rollback and report
            return self._batch_failure(
                "batch_edit", exc, results, written_paths, snapshots
            )

        for result in results:
            result["success"] = True
            result.pop("error", None)
            result["replacements"] = 1
        changed_paths = [
            str(path)
            for path in path_order
            if snapshots.get(path) is None
            or snapshots[path][0] != staged_content[path].encode(self.encoding)
        ]
        return {
            "action_type": "batch_edit",
            "total": len(self.edits),
            "success_count": len(self.edits),
            "success": True,
            "changed": bool(changed_paths),
            "changed_paths": changed_paths,
            "results": results,
        }
