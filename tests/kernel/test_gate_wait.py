"""`gate_wait_ms`: the wait is measured, not inferred (#131 §7).

Two events describe one gate — the decision that opened it and the answer that
resolved it.  Without a shared id the pair can only be guessed from adjacency,
and a guess is not a metric.  These tests pin the id and the fallback timestamp.
"""

from __future__ import annotations

import xenon.kernel  # noqa: F401 — breaks the documented circular import
from tests.kernel.test_north_star import ScriptedStrategy, _runtime
from xenon.kernel.contracts import (
    CallTool,
    Capability,
    PolicyDecisionKind,
    TaskSpec,
    ToolIntent,
)
from xenon.kernel.policies import PermissionMode, PermissionPolicy
from xenon.ledger.events import EventKind
from xenon.ledger.store import Ledger


class _Yes:
    def __init__(self, answer: bool = True) -> None:
        self.answer = answer
        self.asked: list[tuple[str, dict]] = []

    def request(self, view, action, decision) -> bool:
        self.asked.append((getattr(action, "intent", None).capability.value, {}))
        return self.answer


def _policy(tmp_path) -> PermissionPolicy:
    return PermissionPolicy(
        mode=PermissionMode.AUTO_EDIT, workspace=str(tmp_path), allow_approval=True
    )


def _remote() -> CallTool:
    return CallTool(
        ToolIntent(capability=Capability.REMOTE, params={"tool_name": "search_repositories"})
    )


def _run(tmp_path, ledger: Ledger):
    runtime = _runtime(ledger, policies=(_policy(tmp_path),))
    runtime._approval = _Yes()
    return runtime.run(
        TaskSpec(task_id=ledger.task_id, objective="o", workspace=str(tmp_path)),
        ScriptedStrategy([_remote()]),
    )


def test_the_decision_and_the_answer_share_one_gate_id(tmp_path) -> None:
    ledger = Ledger.in_memory("gate-id")
    _run(tmp_path, ledger)

    events = list(ledger.read())
    decisions = [
        event
        for event in events
        if event.kind is EventKind.POLICY_DECISION
        and event.payload.get("kind") == PolicyDecisionKind.REQUIRE_APPROVAL.value
    ]
    approvals = [
        event for event in events if event.kind is EventKind.USER_APPROVAL
    ]

    assert decisions and approvals
    gate_id = decisions[0].payload["gate_id"]
    assert gate_id.startswith("gate-")
    assert approvals[0].payload["gate_id"] == gate_id


def test_every_approval_carries_its_id_so_no_wait_is_uncountable(tmp_path) -> None:
    ledger = Ledger.in_memory("gate-all")
    _run(tmp_path, ledger)

    approvals = [
        event for event in ledger.read() if event.kind is EventKind.USER_APPROVAL
    ]

    assert approvals
    assert all(event.payload.get("gate_id") for event in approvals)


def test_the_escalation_path_stamps_the_moment_it_opened(tmp_path) -> None:
    """That branch has no POLICY_DECISION, so the timestamp must travel on the answer."""

    from tests.kernel.test_escalation import _escalate, _read_only, _spec

    ledger = Ledger.in_memory("gate-esc")
    runtime = _runtime(ledger, policies=(_read_only(tmp_path),))
    runtime._approval = _Yes()

    runtime.run(_spec("gate-esc"), ScriptedStrategy([_escalate("curl x")]))

    approvals = [
        event for event in ledger.read() if event.kind is EventKind.USER_APPROVAL
    ]
    assert approvals
    opened = approvals[0].payload.get("opened_at")
    assert isinstance(opened, float) and opened > 0
