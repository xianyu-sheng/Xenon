"""Deterministic projections over ledger events.

Projections are pure: the same event prefix must produce the same dict (and
therefore the same hash).  They never read the filesystem, the clock or the
network; anything like that belongs in a gateway, not here.
"""

from __future__ import annotations

from typing import Any, Callable, Iterable, Mapping, Sequence

from xenon.kernel.contracts import (
    FsDelete,
    FsWrite,
    TestRun,
    VcsCommit,
    VcsPush,
)
from xenon.ledger.events import (
    Event,
    EventKind,
    EventSource,
    canonical_digest,
    receipt_from_payload,
)

PROJECTION_SCHEMA = "ledger/v1"


def _base(name: str, events: Sequence[Event]) -> dict[str, Any]:
    return {
        "projection": name,
        "schema_version": PROJECTION_SCHEMA,
        "events": len(events),
        "last_seq": events[-1].seq if events else 0,
        "task_id": events[0].task_id if events else "",
    }


def latest_run_events(events: tuple[Event, ...]) -> tuple[Event, ...]:
    """A fresh run resets the kernel state even when the task ID is reused.

    Approval/resume continues without a new start. Preserve the full prefix
    for legacy and single-run ledgers, including any pre-start metadata.
    """
    start = None
    for index in range(len(events) - 1, -1, -1):
        if events[index].kind is EventKind.TASK_STARTED:
            if start is not None:
                return events[start:]
            start = index
    return events


def tool_call_rows(events: Iterable[Event]) -> list[dict[str, Any]]:
    """Pair each start with at most one later terminal event in its run.

    Preserve orphan receipts for historical replay. Overlapping starts with the
    same ID have ambiguous ownership, so do not infer a successful pairing.
    A recovery record can identify a particular start by its ledger sequence.
    """
    rows: list[dict[str, Any]] = []
    pending: dict[str, dict[int, dict[str, Any]]] = {}
    seen: set[str] = set()
    for event in events:
        kind = event.kind
        if kind == EventKind.TASK_STARTED:
            pending.clear()
            seen.clear()
            continue
        if kind not in (EventKind.TOOL_STARTED, EventKind.TOOL_RECEIPT, EventKind.TOOL_INTERRUPTED):
            continue
        payload = event.payload
        receipt = kind == EventKind.TOOL_RECEIPT
        info = payload.get("receipt") if receipt else payload
        if not isinstance(info, Mapping):
            continue
        call = str(info.get("call_id") or "")
        if not call:
            continue
        tool = str(info.get("tool") or "")
        started = kind == EventKind.TOOL_STARTED
        if not started:
            bucket = pending.get(call, {})
            start_seq = None if receipt else payload.get("start_seq")
            if start_seq is None and len(bucket) == 1:
                start_seq = next(iter(bucket))
            match = bucket.get(start_seq) if type(start_seq) is int else None
            if match is not None and (not tool or not match["tool"] or tool == match["tool"]):
                match["receipt" if receipt else "interrupted"] = (event.seq, payload)
                del bucket[start_seq]
                if not bucket:
                    del pending[call]
                continue
            # Old serial gateways could mint a different receipt ID. Avoid
            # inventing an interruption, but give no verification credit.
            if receipt and call not in seen and len(pending) == 1:
                only = next(iter(pending.values()))
                if len(only) == 1:
                    prior = next(iter(only.values()))
                    if tool and prior["tool"] == tool:
                        prior["legacy_receipt"] = True
        row = {
            "call_id": call, "tool": tool,
            "params": (payload.get("params") or {}) if started else {},
            "start_seq": event.seq, "step_id": getattr(event, "step_id", None) or "",
            "started": started, "legacy_receipt": False,
            "receipt": (event.seq, payload) if receipt else None,
            "interrupted": (event.seq, payload) if kind == EventKind.TOOL_INTERRUPTED else None,
        }
        rows.append(row)
        seen.add(call)
        if started:
            pending.setdefault(call, {})[event.seq] = row
    return rows


def open_debt_events(events: Iterable[Event]) -> list[Event]:
    """Current obligations in opening order, retaining the actual source events.

    Replacing a named record preserves its slot. A close followed by a
    reopen creates a new slot. Anonymous entries cannot safely be matched.
    """
    pending: dict[str | int, Event] = {}
    started = False
    for index, event in enumerate(events):
        kind = getattr(event, "kind", None)
        kind = getattr(kind, "value", kind)
        if kind == EventKind.TASK_STARTED:
            # Match latest_run_events, including legacy pre-start metadata.
            if started:
                pending.clear()
            started = True
        elif kind in (EventKind.DEBT_OPENED, EventKind.DEBT_CLOSED):
            payload = getattr(event, "payload", None)
            key = str(payload.get("obligation_id") or "") if isinstance(payload, dict) else ""
            if kind == EventKind.DEBT_OPENED:
                pending[key or index] = event
            elif key:
                pending.pop(key, None)
    return list(pending.values())


def _current_debt(events: Sequence[Event]) -> list[dict[str, Any]]:
    return [dict(event.payload or {}) for event in open_debt_events(events)]


def current_plan_decision(events: tuple[Event, ...]) -> tuple[str, Event | None]:
    """A decision belongs to the latest accepted revision of this run only."""
    current = latest_run_events(events)
    for index in range(len(current) - 1, -1, -1):
        event = current[index]
        if event.kind in (EventKind.PLAN_UPDATED, EventKind.PLAN_PROPOSED):
            return "", None
        if event.kind is not EventKind.PLAN_ACCEPTED:
            continue
        plan = event.payload.get("plan")
        if not isinstance(plan, Mapping):
            return "", None
        digest = canonical_digest(plan)
        for item in reversed(current[index + 1:]):
            if (
                item.kind in (EventKind.PLAN_APPROVED, EventKind.PLAN_REJECTED)
                and item.source is EventSource.USER
                and item.task_id == event.task_id
                and item.payload.get("plan_digest") == digest
            ):
                return digest, item
        return digest, None
    return "", None


def delivery_record(events: Sequence[Event]) -> Mapping[str, Any]:
    """Read the last delivery in an already scoped run, independent of finalization."""
    for event in reversed(events):
        if event.kind is EventKind.DELIVERED:
            payload = event.payload or {}
            # An explicit rejection must not fall back to an earlier record.
            return payload if payload.get("accepted", True) is True else {}
    return {}


def project_task_state(events: Sequence[Event]) -> dict[str, Any]:
    state = _base("task_state", events)
    state.update(
        {
            "objective": "",
            "user_objective": "",
            "phase": "created",
            "plan": None,
            "steps": {},
            "artifacts": [],
            "created_artifacts": [],
            "tests": [],
            "commits": [],
            "pushes": [],
            "claims": [],
            "resolutions": [],
            "debt": _current_debt(events),
            "delivered": None,
            "finalized": None,
            "resumable": False,
            "last_interrupt": None,
        }
    )
    artifacts: set[str] = set()
    created: set[str] = set()

    for event in events:
        payload = event.payload or {}
        if event.kind is EventKind.TASK_STARTED:
            state["objective"] = str(payload.get("objective") or "")
            state["user_objective"] = str(
                payload.get("user_objective") or ""
            )
        elif event.kind is EventKind.STATE_TRANSITION:
            state["phase"] = str(payload.get("to") or state["phase"])
        elif event.kind is EventKind.INTERRUPT:
            state["last_interrupt"] = dict(payload)
            state["resumable"] = bool(payload.get("resumable", True))
        elif event.kind in (EventKind.PLAN_ACCEPTED, EventKind.PLAN_UPDATED):
            state["plan"] = payload.get("plan") or payload
        elif event.kind is EventKind.STEP_STARTED:
            step_id = str(payload.get("step_id") or event.step_id or "")
            state["steps"][step_id] = {
                "task": str(payload.get("task") or ""),
                "status": "running",
            }
        elif event.kind is EventKind.STEP_VERDICT:
            step_id = str(payload.get("step_id") or event.step_id or "")
            item = state["steps"].setdefault(step_id, {})
            item["status"] = str(payload.get("status") or "verdict")
        elif event.kind is EventKind.STEP_CLOSED:
            step_id = str(payload.get("step_id") or event.step_id or "")
            item = state["steps"].setdefault(step_id, {})
            item["status"] = "closed"
        elif event.kind is EventKind.TOOL_RECEIPT:
            receipt_payload = payload.get("receipt")
            if not isinstance(receipt_payload, Mapping):
                continue
            receipt = receipt_from_payload(receipt_payload)
            for effect in receipt.effects:
                if isinstance(effect, FsWrite) and effect.changed:
                    artifacts.update(effect.paths)
                    created.update(effect.created_paths)
                elif isinstance(effect, FsDelete) and effect.changed:
                    artifacts.difference_update(effect.paths)
                    created.difference_update(effect.paths)
                elif isinstance(effect, TestRun):
                    state["tests"].append(
                        {
                            "target": effect.target,
                            "framework": effect.framework,
                            "tests_run": effect.tests_run,
                            "passed": effect.passed,
                            "failed": effect.failed,
                            "errors": effect.errors,
                            "skipped": effect.skipped,
                            **({"deselected": effect.deselected} if effect.deselected else {}),
                            **({"xfailed": effect.xfailed} if effect.xfailed else {}),
                            **({"xpassed": effect.xpassed} if effect.xpassed else {}),
                            "exit_code": effect.exit_code,
                        }
                    )
                elif isinstance(effect, VcsCommit):
                    state["commits"].append(
                        {
                            "sha": effect.sha,
                            "branch": effect.branch,
                            "files": sorted(effect.files),
                        }
                    )
                elif isinstance(effect, VcsPush):
                    state["pushes"].append(
                        {
                            "remote": effect.remote,
                            "branch": effect.branch,
                            "sha": effect.sha,
                        }
                    )
        elif event.kind is EventKind.CLAIM_PROPOSED:
            state["claims"].append(dict(payload))
        elif event.kind is EventKind.CLAIM_RESOLVED:
            state["resolutions"].append(dict(payload))
        elif event.kind is EventKind.DELIVERED:
            state["delivered"] = dict(payload)
        elif event.kind is EventKind.DELIVERY_ATTEMPTED:
            if payload.get("status") == "rolled_back":
                sha = str(payload.get("commit") or "")
                if sha:
                    state["commits"] = [
                        item
                        for item in state["commits"]
                        if item.get("sha") != sha
                    ]
        elif event.kind is EventKind.FINALIZED:
            state["finalized"] = dict(payload)

    state["artifacts"] = sorted(artifacts)
    state["created_artifacts"] = sorted(created)
    return state


def project_plan(events: Sequence[Event]) -> dict[str, Any]:
    state = _base("plan", events)
    state.update({"plan": None, "steps": {}, "versions": 0})
    for event in events:
        if event.kind in (
            EventKind.PLAN_PROPOSED,
            EventKind.PLAN_ACCEPTED,
            EventKind.PLAN_UPDATED,
        ):
            state["plan"] = event.payload.get("plan") or dict(event.payload)
            state["versions"] += 1
        elif event.kind is EventKind.STEP_STARTED:
            step_id = str(event.payload.get("step_id") or event.step_id or "")
            state["steps"][step_id] = {
                "task": str(event.payload.get("task") or ""),
                "status": "running",
            }
        elif event.kind in (EventKind.STEP_VERDICT, EventKind.STEP_CLOSED):
            step_id = str(event.payload.get("step_id") or event.step_id or "")
            item = state["steps"].setdefault(step_id, {})
            item["status"] = (
                "closed"
                if event.kind is EventKind.STEP_CLOSED
                else str(event.payload.get("status") or "verdict")
            )
    return state


def project_evidence(events: Sequence[Event]) -> dict[str, Any]:
    state = _base("evidence", events)
    state.update(
        {
            "receipts": [],
            "claims": [],
            "resolutions": [],
            "verdicts": [],
            "debt": _current_debt(events),
            "audit": [],
            "deliveries": [],
            "finalized": None,
            "legacy_events": [],
        }
    )
    for event in events:
        payload = event.payload or {}
        if event.kind is EventKind.TOOL_RECEIPT:
            receipt_payload = payload.get("receipt")
            if isinstance(receipt_payload, Mapping):
                state["receipts"].append(
                    {
                        "tool": str(receipt_payload.get("tool") or ""),
                        "status": str(receipt_payload.get("status") or ""),
                        "fact_ids": list(payload.get("fact_ids") or ()),
                        "effects": list(receipt_payload.get("effects") or ()),
                    }
                )
        elif event.kind is EventKind.CLAIM_PROPOSED:
            state["claims"].append(dict(payload))
        elif event.kind is EventKind.CLAIM_RESOLVED:
            state["resolutions"].append(dict(payload))
        elif event.kind is EventKind.STEP_VERDICT:
            state["verdicts"].append(dict(payload))
        elif event.kind is EventKind.AUDIT_REPORTED:
            state["audit"].append(dict(payload))
        elif event.kind in (EventKind.DELIVERY_ATTEMPTED, EventKind.DELIVERED):
            state["deliveries"].append(dict(payload))
        elif event.kind is EventKind.FINALIZED:
            state["finalized"] = dict(payload)
        elif event.kind is EventKind.LEGACY_SESSION:
            state["legacy_events"].append(
                {
                    "legacy_id": payload.get("legacy_id"),
                    "legacy_type": payload.get("legacy_type"),
                }
            )
    return state


def project_audit(events: Sequence[Event]) -> dict[str, Any]:
    state = _base("audit", events)
    state.update({"obligations": [], "debt": _current_debt(events), "coverage": [], "gaps": []})
    for event in events:
        payload = event.payload or {}
        if event.kind is EventKind.AUDIT_REPORTED:
            state["coverage"].extend(dict(item) for item in payload.get("coverage") or ())
            state["gaps"].extend(dict(item) for item in payload.get("gaps") or ())
            state["obligations"].extend(
                dict(item) for item in payload.get("obligations") or ()
            )
    return state


PROJECTIONS: Mapping[str, Callable[[Sequence[Event]], dict[str, Any]]] = {
    "task": project_task_state,
    "task_state": project_task_state,
    "plan": project_plan,
    "evidence": project_evidence,
    "audit": project_audit,
}


def project(name: str, events: Iterable[Event]) -> dict[str, Any]:
    try:
        function = PROJECTIONS[name]
    except KeyError as exc:
        raise KeyError(
            f"unknown projection {name!r}; available: {sorted(PROJECTIONS)}"
        ) from exc
    return function(tuple(events))


def project_all(events: Iterable[Event]) -> dict[str, dict[str, Any]]:
    materialized = tuple(events)
    return {
        name: function(materialized)
        for name, function in PROJECTIONS.items()
        if name != "task"
    }
