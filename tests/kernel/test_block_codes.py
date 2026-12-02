"""A blocked run says *why* in a token, not only in a sentence.

Found by running ``xenon_run_task`` with ``permission="read-only"`` against an
objective that needs a write.  The payload answered with a sentence:

    "escalation needs an approver: no interactive terminal; re-run with
     --permission bypass or from a TTY（范围：edit）"

plus four decisive facts, all prose.  A client that wants to *act* on that — ask
the human, raise the permission, or give up — has to parse English with a
Chinese parenthetical.  So the cause is now written where the kernel knows it
(the policy decision, the terminal transition) and projected as ``code``, while
the sentences stay exactly as they were.
"""

from __future__ import annotations

from pathlib import Path

from tests.kernel.test_permissions import _call, _decision
from xenon.kernel.contracts import BLOCK_CODES, Capability, PolicyDecisionKind
from xenon.kernel.policies import PermissionMode, PermissionPolicy
from xenon.ledger.events import EventKind, EventSource
from xenon.ledger.store import Ledger
from xenon.replay import why

# ── where the cause is decided ──────────────────────────────────────────────


def test_a_read_only_veto_names_itself_as_a_permission_denial(tmp_path: Path) -> None:
    policy = PermissionPolicy(mode=PermissionMode.READ_ONLY, workspace=str(tmp_path))

    decision = _decision(policy, _call(Capability.EDIT, file_path="a.py"), str(tmp_path))

    assert decision.kind is PolicyDecisionKind.VETO
    assert decision.cause == "permission_denied"
    assert decision.cause in BLOCK_CODES


def test_a_write_that_needs_a_human_names_itself_as_needing_one(
    tmp_path: Path,
) -> None:
    """`scoped` refuses rather than asks when there is nobody to ask."""

    policy = PermissionPolicy(mode=PermissionMode.SCOPED, workspace=str(tmp_path))

    decision = _decision(policy, _call(Capability.EDIT, file_path="a.py"), str(tmp_path))

    assert decision.kind is PolicyDecisionKind.VETO
    assert decision.cause == "needs_approver"


def test_an_approval_request_is_tagged_as_needing_an_approver(tmp_path: Path) -> None:
    policy = PermissionPolicy(
        mode=PermissionMode.READ_ONLY,
        workspace=str(tmp_path),
        allow_approval=True,
    )

    decision = _decision(
        policy, _call(Capability.REMOTE, tool_name="github:search"), str(tmp_path)
    )

    assert decision.kind is PolicyDecisionKind.REQUIRE_APPROVAL
    assert decision.cause == "needs_approver"


def test_every_code_the_kernel_can_write_is_in_the_closed_set() -> None:
    """The set is documented, so a typo becomes a failing test, not a surprise."""

    assert BLOCK_CODES == (
        "needs_user_input",
        "needs_approver",
        "permission_denied",
        "budget_exhausted",
        "plan_invalid",
        "unknown",
    )


# ── the projection ──────────────────────────────────────────────────────────


def _ledger(tmp_path: Path) -> Ledger:
    return Ledger(tmp_path / "x.ledger.jsonl", "t1")


def test_why_reports_the_code_written_by_the_kernel(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    ledger.append(
        EventKind.POLICY_DECISION,
        EventSource.GATE,
        {
            "kind": "veto",
            "reason": "read-only mode",
            "scope": ["edit"],
            "cause": "permission_denied",
        },
    )
    ledger.append(
        EventKind.STATE_TRANSITION,
        EventSource.RUNTIME,
        {
            "from": "running",
            "to": "blocked",
            "reason": "read-only mode",
            "cause": "permission_denied",
        },
    )

    data = why(ledger.read())

    assert data["code"] == "permission_denied"
    assert data["reason"]


def test_why_says_unknown_rather_than_guessing_from_the_sentence(
    tmp_path: Path,
) -> None:
    """Ledgers written before causes existed have none, and guessing rots."""

    ledger = _ledger(tmp_path)
    ledger.append(
        EventKind.POLICY_DECISION,
        EventSource.GATE,
        {"kind": "veto", "reason": "read-only mode", "scope": ["edit"]},
    )

    assert why(ledger.read())["code"] == "unknown"


def test_a_crash_reports_the_classified_failure_kind(tmp_path: Path) -> None:
    """A failed run has no veto: its code is the failure classification."""

    ledger = _ledger(tmp_path)
    ledger.append(
        EventKind.STATE_TRANSITION,
        EventSource.RUNTIME,
        {
            "from": "running",
            "to": "failed",
            "reason": "strategy error (llm): 401 unauthorized",
            "failure": {"kind": "llm", "retryable": False, "status": 401},
        },
    )

    assert why(ledger.read())["code"] == "llm"
