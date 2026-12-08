"""``/evidence`` — 证据账本自证视图（只读 kernel ledger）。

默认看当前 kernel 回合的账本：链核验 + 逐声明裁决 +（``raw``）逐条哈希。
``/evidence kernel`` 显式看当前 ledger；``/evidence <task-id>`` 按任务查找。
所有核验都是确定性的（重算哈希 + 前驱链接），无 LLM 调用。
"""

from __future__ import annotations

from typing import Any

from xenon.repl.command_registry import command_handler, register_command

register_command(
    "/evidence",
    "查看证据账本（链核验 + 逐声明裁决 + 逐条哈希）",
    "/evidence [kernel|<task-id>] [raw]",
)


@command_handler("/evidence")
def _cmd_evidence(*, args: str, session_state: dict, **kwargs: Any) -> str:
    from xenon.repl.kernel_evidence import (
        find_kernel_evidence,
        load_kernel_evidence,
        render_kernel_evidence,
    )

    repl = session_state.get("_repl")
    parts = (args or "").strip().split()
    arg = parts[0].lower() if parts else ""
    raw = len(parts) >= 2 and parts[-1].lower() in {"raw", "--raw"}
    if arg in {"raw", "--raw"}:
        arg, raw = "", True

    pointer = getattr(repl, "_last_kernel_ledger", None)
    if arg in {"", "kernel"}:
        evidence = load_kernel_evidence(pointer) if pointer else None
        if evidence is None:
            return "（当前会话没有可读的 kernel ledger；kernel 回合后可用 /evidence）"
        return render_kernel_evidence(evidence, raw=raw)

    evidence = find_kernel_evidence(arg)
    if evidence is not None:
        return render_kernel_evidence(evidence, raw=raw)
    return f"（未找到 kernel ledger：{arg}）"
