"""Ledger-native recall: bounded, session-scoped, permission-isolated.

The ledger replacement for ``tests/test_session_recall.py``: each turn is one
ledger, so a recall scores each turn's objective + answer + written paths
against the request's anchors.  Only facts are surfaced; the block is marked as
read-only reference, never authorization.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

from xenon.kernel.recall import extract_anchors, needs_recall, recall


def _turn(
    tmp_path: Path,
    name: str,
    *,
    session: str,
    objective: str,
    paths: tuple[str, ...] = (),
) -> Path:
    from xenon.kernel.contracts import FsWrite, ReceiptStatus, ToolReceipt
    from xenon.ledger.events import EventKind, EventSource, receipt_event_payload
    from xenon.ledger.store import Ledger

    path = tmp_path / f"{name}.jsonl"
    ledger = Ledger(path, name)
    ledger.append(
        EventKind.TASK_STARTED,
        EventSource.RUNTIME,
        {
            "objective": objective,
            "user_objective": objective,
            "workspace": str(tmp_path),
            "session_id": session,
        },
    )
    if paths:
        receipt = ToolReceipt(
            receipt_id=f"r-{name}",
            call_id=f"c-{name}",
            task_id=name,
            tool="apply_patch",
            status=ReceiptStatus.OK,
            effects=(FsWrite(paths=paths, hashes={p: "h" for p in paths}),),
        )
        ledger.append(
            EventKind.TOOL_RECEIPT, EventSource.TOOL, receipt_event_payload(receipt)
        )
    ledger.append(
        EventKind.DELIVERED, EventSource.RUNTIME, {"answer": f"done {objective}"}
    )
    ledger.append(
        EventKind.FINALIZED, EventSource.RUNTIME, {"evidence_status": "verified"}
    )
    return path


def _stamp(paths: list[Path]) -> None:
    for offset, item in enumerate(paths):
        os.utime(item, (time.time() + offset, time.time() + offset))


def test_reference_signal_and_anchors_are_the_kernel_home() -> None:
    assert needs_recall("之前那个 quicksort.py 最后写到哪了")
    assert needs_recall("上次的任务继续一下")
    assert not needs_recall("帮我写一个新的排序脚本")

    tokens, grams = extract_anchors("quicksort.py 写到桌面")
    assert "quicksort.py" in tokens
    assert "桌面" in grams or "写到" in grams


def test_recall_finds_the_turn_that_wrote_the_path(tmp_path: Path) -> None:
    a = _turn(tmp_path, "a", session="s", objective="实现排序", paths=("quicksort.py",))
    b = _turn(tmp_path, "b", session="s", objective="修缓存", paths=("cache.py",))
    current = _turn(tmp_path, "cur", session="s", objective="继续")
    _stamp([a, b, current])

    block = recall(
        "之前 quicksort.py 写到哪了",
        ledger_path=current,
        workspace=str(tmp_path),
        session_id="s",
    )

    assert "只读参考" in block
    assert "quicksort.py" in block
    assert "修缓存" not in block


def test_recall_is_scoped_to_the_session(tmp_path: Path) -> None:
    a = _turn(tmp_path, "a", session="s1", objective="改写 quicksort.py")
    current = _turn(tmp_path, "cur", session="s1", objective="继续")
    # Another session also touched quicksort.py — it must not leak in.
    other = _turn(tmp_path, "b", session="s2", objective="重构 quicksort.py")
    _stamp([a, other, current])

    block = recall(
        "之前 quicksort.py",
        ledger_path=current,
        workspace=str(tmp_path),
        session_id="s1",
    )

    assert "改写 quicksort.py" in block
    assert "重构 quicksort.py" not in block


def test_recall_returns_empty_without_a_hit(tmp_path: Path) -> None:
    _turn(tmp_path, "a", session="s", objective="实现排序", paths=("quicksort.py",))
    current = _turn(tmp_path, "cur", session="s", objective="继续")

    assert (
        recall(
            "完全无关的海洋生物",
            ledger_path=current,
            workspace=str(tmp_path),
            session_id="s",
        )
        == ""
    )


def test_recall_is_empty_without_anchors_or_ledgers(tmp_path: Path) -> None:
    current = _turn(tmp_path, "cur", session="s", objective="继续")

    # 无锚点：直接返回空，不读账本。
    assert (
        recall("嗯", ledger_path=current, workspace=str(tmp_path), session_id="s") == ""
    )
    # 无账本：同样空。
    assert recall("之前 quicksort.py", ledger_path=None) == ""
