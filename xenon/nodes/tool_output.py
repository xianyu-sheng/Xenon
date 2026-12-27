"""Deterministic model-facing projection of a tool result.

The evidence/tracker view remains the original observation.  This module only
builds the shorter, structured text injected into the model prompt, with a
``result_id`` that points at the full result cache.
"""

from __future__ import annotations

import re
from typing import Any

MAX_MODEL_CHARS = 2400
_ERROR_RE = re.compile(
    r"(?:FAILED|ERROR|Traceback|AssertionError|E\s+|fatal:|permission denied|"
    r"错误|失败|异常|not found|不存在)",
    re.IGNORECASE,
)


def _clip_lines(text: str, *, head: int = 8, tail: int = 12) -> str:
    lines = str(text or "").splitlines()
    if len(lines) <= head + tail:
        return "\n".join(lines)
    return "\n".join(lines[:head] + ["…（中间已省略）…"] + lines[-tail:])


def _command_view(raw: dict[str, Any], evidence: str, result_id: str) -> str:
    stdout = str(raw.get("stdout") or raw.get("content") or "")
    stderr = str(raw.get("stderr") or "")
    text = stdout or stderr or evidence
    lines = text.splitlines()
    error_lines = [
        line.strip()
        for line in lines
        if _ERROR_RE.search(line) and line.strip()
    ][:12]
    body = _clip_lines(text, head=8, tail=12)
    exit_code = raw.get("returncode", raw.get("exit_code", "?"))
    success = bool(raw.get("success", False))
    parts = [
        f"[command] {'success' if success else 'failed'} | exit={exit_code}",
        f"result_id: {result_id}",
    ]
    if error_lines:
        parts.append("关键错误:")
        parts.extend(f"- {line[:220]}" for line in error_lines)
    parts.append("输出摘要:")
    parts.append(body)
    return "\n".join(parts)


def _read_view(raw: dict[str, Any], evidence: str, result_id: str) -> str:
    path = str(raw.get("file_path") or raw.get("path") or "")
    content = str(raw.get("content") or evidence or "")
    total = raw.get("total_lines")
    start = raw.get("from_line")
    end = raw.get("to_line")
    header = f"[read_file] {path}"
    if total is not None:
        header += f" | lines {start or 1}-{end or total}/{total}"
    header += f" | result_id: {result_id}"
    return f"{header}\n{_clip_lines(content, head=12, tail=12)}"


def _search_view(
    raw: dict[str, Any], evidence: str, result_id: str, tool: str = "search"
) -> str:
    matches = raw.get("matches") or []
    lines = []
    for item in matches[:30]:
        if isinstance(item, dict):
            where = item.get("file", "?")
            if item.get("line") is not None:
                where = f"{where}:{item.get('line')}"
            lines.append(f"{where}: {str(item.get('content', ''))[:180]}")
        else:
            lines.append(str(item)[:180])
    total = raw.get("match_count")
    if total is None:
        total = len(matches)
    truncated = bool(
        raw.get("truncated")
        or raw.get("scan_truncated")
        or raw.get("next_cursor")
    )
    if not lines:
        # "zero matches" and "the walk never looked" are different answers;
        # the header below carries the caveats so the model can tell them apart.
        lines = ["（无匹配条目）" if total == 0 else "（命中条目未随本页返回）"]
    header = (
        f"[{tool}] matches={total} "
        f"returned={raw.get('returned_count', len(matches))} "
        f"scanned={raw.get('files_scanned', 0)} "
        f"truncated={truncated}"
    )
    pattern = str(raw.get("pattern") or "")
    if pattern:
        header += f" | pattern: {pattern[:80]}"
    header += f" | result_id: {result_id}"
    notes = []
    if raw.get("scan_truncated"):
        notes.append("扫描达到文件/时间上限，结果可能不完整（收窄 path 再搜）")
    skipped = raw.get("skipped_large") or 0
    if skipped:
        notes.append(f"跳过 {skipped} 个超过大小上限的文件")
    body = "\n".join(lines[:30])
    if notes:
        body += "\n(" + "；".join(notes) + ")"
    return f"{header}\n{body}"


def _list_view(raw: dict[str, Any], evidence: str, result_id: str) -> str:
    files = raw.get("files") or []
    lines = [str(item) for item in files[:50]]
    if not lines:
        lines = [str(evidence or "（空目录）")[:MAX_MODEL_CHARS]]
    return (
        f"[list_files] count={raw.get('count', len(files))} "
        f"returned={raw.get('returned_count', len(files))} "
        f"truncated={bool(raw.get('truncated'))} | result_id: {result_id}\n"
        + "\n".join(lines)
    )


def _mutation_errors(raw: dict[str, Any], *, cached: bool) -> str:
    results = raw.get("results")
    if not isinstance(results, list):
        return ""
    detail = []
    for row in results:
        if not isinstance(row, dict) or not row.get("error"):
            continue
        reason = str(row["error"])
        if reason == "事务包含无效操作，已整体取消":
            continue
        idx = row.get("index")
        where = row.get("file") or row.get("path") or "?"
        label = f"第 {idx} 项" if idx is not None else "项"
        # Uncached receipts only need the reason. The following lines
        # may contain a nearby source excerpt from a failed text match.
        if not cached:
            reason = reason.partition("\n")[0]
        detail.append(f"- {label}（{where}）：{reason}")
    return "逐项诊断:\n" + "\n".join(detail) if detail else ""


def _mutation_view(
    raw: dict[str, Any], evidence: str, result_id: str, tool: str
) -> str:
    """Project an edit/write result for the model.

    On failure the model needs the *specific* reason, not just the summary:
    a ``batch_edit``/``apply_patch`` preflight rejects the whole batch when one
    edit fails, and the per-edit ``results`` carry the actionable detail (which
    edit, which file, and the nearby-context hint when ``old_text`` did not
    match).  Surfacing them here keeps the ``error`` field clean for the
    terminal/retry classifier while giving the model enough to fix the patch.
    """
    success = bool(raw.get("success", False))
    parts = [f"[{tool}] {'success' if success else 'failed'} | result_id: {result_id}"]
    if success:
        changed = raw.get("changed_paths") or raw.get("committed_paths") or []
        if changed:
            parts.append("已修改: " + ", ".join(str(p) for p in changed))
        else:
            paths = []
            for f in raw.get("files") or []:
                if isinstance(f, dict) and f.get("path"):
                    paths.append(str(f["path"]))
            if paths:
                parts.append("已写入: " + ", ".join(paths))
            else:
                parts.append("（执行成功，无文本输出）")
    else:
        err = str(raw.get("error") or evidence or "")
        # `edit_file` keeps its nearby-context hint in a separate field so the
        # clean `error` can be regex-classified; re-join them for the model.
        hint = str(raw.get("hint") or "")
        if hint:
            err = f"{err}{hint}" if err else hint
        if err:
            parts.append("错误: " + err)
        if detail := _mutation_errors(raw, cached=True):
            parts.append(detail)
    return "\n".join(parts)


def build_model_observation(
    tool: str,
    raw: Any,
    evidence: str,
    result_id: str,
) -> str | None:
    """Return a bounded structured view, or ``None`` to keep legacy text."""

    payload = raw if isinstance(raw, dict) else {}
    if not result_id:
        if tool in {"apply_patch", "batch_edit", "batch_write"} and payload.get("success") is False:
            if detail := _mutation_errors(payload, cached=False):
                return (evidence + "\n" + detail)[:MAX_MODEL_CHARS]
        return None
    if tool in {"command", "run_script", "run_tests"}:
        view = _command_view(payload, evidence, result_id)
    elif tool == "read_file":
        view = _read_view(payload, evidence, result_id)
    elif tool in {"search", "search_files"}:
        # ``search`` is the core alias: it degrades to a directory listing when
        # no pattern is given, which is a different view, not a search miss.
        if str(payload.get("action_type") or "") == "list_files":
            view = _list_view(payload, evidence, result_id)
        else:
            view = _search_view(payload, evidence, result_id, tool=tool)
    elif tool == "list_files":
        view = _list_view(payload, evidence, result_id)
    elif tool in {"git", "github_fetch", "web_fetch", "docs_fetch"}:
        view = _command_view(payload, evidence, result_id)
    elif tool in {
        "apply_patch",
        "batch_edit",
        "batch_write",
        "write_file",
        "append_file",
        "edit_file",
    }:
        view = _mutation_view(payload, evidence, result_id, tool=tool)
    else:
        # Unknown tools keep the original observation; the cache is still
        # available through tool_result_read.
        return None
    # Spell out the whole action: a bare "use tool_result_read" was answered
    # with capability "read" and file_path "tool_result_read", i.e. the model
    # copied the tool name into a path slot.  The literal call leaves nothing
    # to translate.
    suffix = (
        "\n\n完整结果可按需读取："
        '{"action":"call_tool","capability":"read","prefer":"tool_result_read",'
        f'"params":{{"result_id":"{result_id}","mode":"raw"}}}}'
    )
    if len(view) > MAX_MODEL_CHARS:
        view = view[:MAX_MODEL_CHARS] + "\n…（模型视图已截断，完整内容在缓存）"
    return view + suffix
