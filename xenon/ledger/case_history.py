"""Read per-invocation test evidence without collapsing retries."""
from __future__ import annotations

from typing import Any, Iterable

from xenon.kernel.contracts import TestRun
from xenon.ledger.events import (
    Event,
    EventKind,
    effect_to_payload,
    receipt_from_payload,
)


def case_history(
    events: Iterable[Event], *, receipt_id: str = "", node_id: str = ""
) -> list[dict[str, Any]]:
    """List all runs or inspect one receipt, optionally by exact pytest node ID."""
    rows = []
    for event in events:
        if event.kind is not EventKind.TOOL_RECEIPT:
            continue
        raw = event.payload.get("receipt")
        if not raw or (receipt_id and raw.get("receipt_id") != receipt_id):
            continue
        receipt = receipt_from_payload(raw)
        for run in receipt.effects:
            if not isinstance(run, TestRun):
                continue
            row = effect_to_payload(run)
            row.update(task_id=event.task_id, seq=event.seq, receipt_id=receipt.receipt_id,
                       call_id=receipt.call_id, revision=run.revision, case_coverage=run.case_coverage)
            cases = dict(run.cases)
            if node_id:
                row.pop("cases", None)
                missing = "not_recorded" if run.case_coverage == "complete" else "unknown"
                row.update(node_id=node_id, outcome=cases.get(node_id, missing))
            else:
                row["cases"] = cases
            rows.append(row)
    return rows
