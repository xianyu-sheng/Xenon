"""Exact scalar lookups over one complete flat-text read. No filesystem access."""

from __future__ import annotations

import hashlib
import re
from typing import Any, Mapping

from xenon.kernel.paths import path_key
from xenon.ledger.events import Event, EventKind, EventSource, fact_id

_FILE = r"([A-Za-z0-9_][A-Za-z0-9_-]{0,79}\.(?:txt|conf|cfg))"
_KEY = r"([A-Za-z_][A-Za-z_0-9-]{0,79})"
_REQUESTS = (
    re.compile(
        rf"Read +{_FILE}(?:,| and) +(?:reply with|return|output) +only +the +value +of +{_KEY}\.?",
        re.I | re.ASCII,
    ),
    re.compile(rf"读取 *{_FILE} *[，,] *只(?:回答|输出|返回) *{_KEY} *的值[。.]?"),
)


def request(objective: str, user_objective: str = "") -> tuple[str, str] | None:
    if not isinstance(objective, str) or not isinstance(user_objective, str):
        return None
    if user_objective and user_objective.strip() != objective.strip():
        return None
    for pattern in _REQUESTS:
        if match := pattern.fullmatch(objective.strip()):
            if re.fullmatch(
                r"(?i:con|prn|aux|nul|com[0-9]|lpt[0-9])", match[1].split(".")[0]
            ):
                return None
            return match[1], match[2]
    return None


def scalar(
    query: tuple[str, str], workspace: str, receipt: Mapping[str, Any]
) -> str | None:
    """Also used on bounded model views. Never parse a clipped prefix."""
    filename, key = query
    effects = receipt.get("effects")
    if (
        receipt.get("tool") != "read"
        or receipt.get("status") != "ok"
        or not isinstance(effects, (list, tuple))
        or len(effects) != 1
    ):
        return None
    effect = effects[0]
    if not isinstance(effect, Mapping) or effect.get("type") != "read":
        return None
    path, text = effect.get("path"), effect.get("content")
    if (
        not isinstance(workspace, str)
        or not workspace
        or not isinstance(path, str)
        or not isinstance(text, str)
        or path_key(path, workspace) != path_key(filename, workspace)
        or len(text) > 8192
        or not text.isascii()
        or hashlib.sha256(text.encode()).hexdigest() != effect.get("content_hash")
    ):
        return None
    values = {}
    for line in text.split("\n"):
        if not line.strip(" \t"):
            continue
        match = re.fullmatch(
            rf"[ \t]*{_KEY}[ \t]*=[ \t]*([A-Za-z0-9_./:+-]+)[ \t]*", line
        )
        if not match or match[1] in values:
            return None
        values[match[1]] = match[2]
    return values.get(key)


def answer_fact(events: tuple[Event, ...], answer: str) -> str | None:
    """Require one start, one successful read, and no intervening/extra calls."""
    relevant = [
        e
        for e in events
        if e.kind
        in (
            EventKind.TASK_STARTED,
            EventKind.TOOL_STARTED,
            EventKind.TOOL_RECEIPT,
            EventKind.CLAIM_PROPOSED,
            EventKind.TOOL_INTERRUPTED,
            EventKind.STEP_VERDICT,
            EventKind.DELIVERED,
        )
    ]
    if [e.kind for e in relevant] != [
        EventKind.TASK_STARTED,
        EventKind.TOOL_STARTED,
        EventKind.TOOL_RECEIPT,
        EventKind.STEP_VERDICT,
        EventKind.DELIVERED,
    ]:
        return None
    if [e.source for e in relevant] != [
        EventSource.RUNTIME,
        EventSource.RUNTIME,
        EventSource.TOOL,
        EventSource.GATE,
        EventSource.RUNTIME,
    ] or len({e.task_id for e in relevant}) != 1:
        return None
    task, start, row, verdict, delivery = (e.payload for e in relevant)
    query = request(task.get("objective") or "", task.get("user_objective") or "")
    receipt = row.get("receipt")
    if (
        not query
        or delivery.get("answer") != answer
        or delivery.get("claims")
        or delivery.get("gaps")
        or not isinstance(task.get("constraints"), (list, tuple))
        or not receipt
        or not isinstance(receipt, Mapping)
        or not receipt.get("receipt_id")
        or verdict.get("stage") != "v0"
        or verdict.get("status") != "satisfied"
        or verdict.get("obligation_id") != receipt["receipt_id"]
        or "permission:read_only" not in (task.get("constraints") or ())
        or start.get("tool") != "read"
        or start.get("params") != {"file_path": query[0]}
        or not start.get("call_id")
        or start["call_id"] != receipt.get("call_id")
        or receipt.get("task_id") != relevant[0].task_id
        or not answer
        or scalar(query, task.get("workspace", ""), receipt) != answer
    ):
        return None
    proof = fact_id(receipt["effects"][0])
    return proof if row.get("fact_ids") == [proof] else None
