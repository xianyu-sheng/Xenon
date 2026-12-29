"""Storage and operation pairing for one workspace's MCP content checkpoints."""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from xenon.ledger.events import EventKind
from xenon.ledger.store import Ledger
from xenon.utils.locking import InterProcessFileLock


def workspace_id(root: Path) -> str:
    return hashlib.sha256(os.fsencode(root)).hexdigest()


@contextmanager
def transaction(
    directory: Path, root: Path, key: str, *, start: bool
) -> Iterator[Ledger]:
    """Reload and verify inside the write lock, including when resuming elsewhere."""
    if not re.fullmatch("[0-9a-f]{32}", key):
        raise ValueError("unknown checkpoint_id")
    folder = directory / "checkpoints" / workspace_id(root)
    path = folder / f"{key}.jsonl"
    if not start and not path.is_file():
        raise ValueError("unknown checkpoint_id for this workspace")
    if not path.resolve().is_relative_to(directory) or path.is_symlink():
        raise ValueError("invalid checkpoint location")
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    with InterProcessFileLock(path.with_suffix(".lock")):
        if start and path.exists():
            raise ValueError("checkpoint already exists")
        ledger = Ledger.open(path, key)
        if not start:
            result = ledger.verify()
            events = ledger.read()
            if not result.valid or not events or result.anchor_seq != len(events):
                raise ValueError(
                    f"invalid checkpoint ledger: {result.reason or 'missing or stale anchor'}"
                )
            if (
                events[0].payload.get("workspace_id") != workspace_id(root)
                or events[0].payload.get("action") != "start"
                or any(
                    e.kind != EventKind.CONTENT_CHECKPOINT or e.task_id != key
                    for e in events
                )
            ):
                raise ValueError("checkpoint workspace or session mismatch")
        before = ledger.watermark()
        yield ledger
        # The general ledger accepts a missing anchor. Durable checkpoints
        # must confirm it before acknowledging a newly recorded observation.
        if ledger.watermark() != before:
            report = ledger.verify()
            if not report.valid or report.anchor_seq != ledger.watermark():
                raise ValueError("invalid checkpoint ledger: cannot confirm new anchor")


def _identity(op):
    return op["reported_actor"], op["call_id"]


def pending_calls(events) -> dict:
    pending = {}
    for event in events:
        payload = event.payload
        op = payload["operation"]
        if payload["action"] == "before":
            pending[_identity(op)] = op
        elif payload["action"] == "after":
            del pending[_identity(op)]
    return pending


def interval(
    history, action: str, operation: dict | None, limit: int
) -> dict[str, Any]:
    """The interval ending at 'before' predates the incoming operation."""
    pending = pending_calls(history)
    if action in ("before", "after") and not operation:
        raise ValueError("before and after require operation")
    if action == "after":
        if pending.get(_identity(operation)) != operation:
            raise ValueError("after requires an identical pending operation")
    elif operation and any(
        e.payload["operation"]
        and _identity(e.payload["operation"]) == _identity(operation)
        for e in history
    ):
        raise ValueError("duplicate operation call_id for this actor")
    if action == "finish" and pending:
        raise ValueError("pending operations must have an after event before finish")
    future = len(pending) + int(action == "before") - int(action == "after")
    if action != "finish" and len(history) + 1 + future >= limit:
        raise ValueError("checkpoint limit reached, use finish")
    actors = list(pending.values())
    if action in ("observe", "finish") and operation:
        actors.append(operation)
    return {
        "interval_operations": actors,
        "overlap": len(actors) > 1,
    }
