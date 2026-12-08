"""C：/rewind 与 /fork（会话回退与分叉）。"""

from __future__ import annotations

from pathlib import Path

from xenon.repl.command_groups.rewind import _cmd_fork
from xenon.repl.model_registry import ModelRegistry
from xenon.repl.repl import REPL


def _make_repl(tmp_path, monkeypatch) -> REPL:
    monkeypatch.setenv("XENON_SESSION_EVENTS_DIR", str(tmp_path))
    registry = ModelRegistry()
    registry.add_model("openai/test", "test")
    return REPL(registry=registry, streaming=False)


def _seed(repl: REPL) -> None:
    repl.ctx_mgr.add_user_message("任务一")
    repl.ctx_mgr.add_assistant_message("一完成")
    repl.ctx_mgr.add_user_message("任务二")
    repl.ctx_mgr.add_assistant_message("二完成")


def test_rewind_truncates_context_and_clears_pending_action(monkeypatch, tmp_path):
    repl = _make_repl(tmp_path, monkeypatch)
    _seed(repl)

    ok, artifacts = repl._rewind_to_turn(1)

    assert ok is True
    assert artifacts == []  # 无 kernel ledger 时产物为空（账本只读）
    roles = [t.role for t in repl.ctx_mgr.history]
    assert roles.count("user") == 1
    assert repl._pending_action is None


def test_rewind_invalid_turn_fails(monkeypatch, tmp_path):
    repl = _make_repl(tmp_path, monkeypatch)
    _seed(repl)
    ok, artifacts = repl._rewind_to_turn(9)
    assert ok is False
    assert artifacts == []


def test_artifacts_since_turn_reads_the_kernel_ledger(monkeypatch, tmp_path):
    """产物清单读 kernel 账本的 fs_write，不再依赖 session 事件日志（双轨收口）。"""

    import os
    import time

    from xenon.kernel.contracts import FsWrite, ReceiptStatus, ToolReceipt
    from xenon.ledger.events import EventKind, EventSource, receipt_event_payload
    from xenon.ledger.store import Ledger

    repl = _make_repl(tmp_path, monkeypatch)
    workspace = str(tmp_path)
    session_id = repl._session_id

    def _turn(name: str, index: int, paths: tuple[str, ...]) -> "Path":
        path = tmp_path / f"{name}.jsonl"
        ledger = Ledger(path, name)
        ledger.append(
            EventKind.TASK_STARTED,
            EventSource.RUNTIME,
            {"objective": name, "workspace": workspace, "session_id": session_id},
        )
        if paths:
            receipt = ToolReceipt(
                receipt_id=f"r-{index}",
                call_id=f"c-{index}",
                task_id=name,
                tool="apply_patch",
                status=ReceiptStatus.OK,
                effects=(FsWrite(paths=paths, hashes={p: "h" for p in paths}),),
            )
            ledger.append(
                EventKind.TOOL_RECEIPT,
                EventSource.TOOL,
                receipt_event_payload(receipt),
            )
        ledger.append(EventKind.DELIVERED, EventSource.RUNTIME, {"answer": "done"})
        ledger.append(
            EventKind.FINALIZED, EventSource.RUNTIME, {"evidence_status": "verified"}
        )
        return path

    t1 = _turn("t1", 1, ("a.py",))
    t2 = _turn("t2", 2, ("b.py",))
    t3 = _turn("t3", 3, ("c.py",))
    for offset, item in enumerate((t1, t2, t3)):
        os.utime(item, (time.time() + offset, time.time() + offset))

    repl._last_kernel_ledger = t3
    assert repl._artifacts_since_turn(1) == ["b.py", "c.py"]


def test_fork_creates_new_session_id(monkeypatch, tmp_path):
    repl = _make_repl(tmp_path, monkeypatch)
    _seed(repl)
    old_id = repl._session_id

    output = _cmd_fork(args="1", session_state={"_repl": repl})

    assert "已分叉" in output
    assert repl._session_id != old_id
    assert repl._forked_from == old_id
    # 双轨收口：分叉是新会话，不再复制旧会话的事件前缀。
    roles = [t.role for t in repl.ctx_mgr.history]
    assert roles.count("user") == 1
