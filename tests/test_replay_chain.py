"""`/chain` — one tool call's causal line (#447).

Four shapes the issue asks to lock down: a normal call, a call stopped by policy
before it started, a call with no receipt (crash), and a call whose fact is later
cited by a claim.  The fourth one is why this projection exists: "this receipt
proved something" is only checkable if you can see who cited it.

The rule this file defends hardest: **no receipt means `unknown`**. An interrupted
call may or may not have run, and reporting it as a success is exactly the class
of lie Xenon exists to prevent.
"""

from __future__ import annotations

from pathlib import Path

import xenon.kernel  # noqa: F401 — ledger<->kernel import cycle
from xenon.ledger.events import EventKind, EventSource
from xenon.ledger.store import Ledger
from xenon.replay import render_chain, tool_chain


def _ledger(tmp_path: Path) -> Ledger:
    return Ledger(tmp_path / "chain.ledger.jsonl", "t1")


def _start(ledger: Ledger, call_id: str = "c1", tool: str = "bash") -> None:
    ledger.append(
        EventKind.STEP_STARTED,
        EventSource.RUNTIME,
        {"kind": "act", "intent": "run the tests"},
        step_id="s1",
    )
    ledger.append(
        EventKind.TOOL_STARTED,
        EventSource.RUNTIME,
        {"call_id": call_id, "tool": tool, "params": {"command": "pytest -q"}},
        step_id="s1",
    )


def _receipt(
    ledger: Ledger,
    *,
    call_id: str = "c1",
    tool: str = "bash",
    status: str = "ok",
    fact_ids: tuple[str, ...] = ("fact-1",),
) -> None:
    ledger.append(
        EventKind.TOOL_RECEIPT,
        EventSource.TOOL,
        {
            "receipt": {
                "receipt_id": f"r-{call_id}",
                "call_id": call_id,
                "task_id": "t1",
                "step_id": "s1",
                "tool": tool,
                "status": status,
                "exit_code": 0 if status == "ok" else 1,
                "effects": [],
                "declared_effects": ["command"],
                "observed_effects": ["command"],
                "raw_ref": "",
                "error": "" if status == "ok" else "boom",
            },
            "fact_ids": list(fact_ids),
        },
        step_id="s1",
    )


def test_a_normal_call_shows_trigger_effects_and_verdict(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    _start(ledger)
    _receipt(ledger)
    ledger.append(
        EventKind.STEP_VERDICT,
        EventSource.GATE,
        {
            "obligation_id": "test_passed",
            "stage": "v0",
            "status": "satisfied",
            "fact_ids": ["fact-1"],
            "reason": "receipt status ok",
        },
        step_id="s1",
    )

    data = tool_chain(ledger.read())
    selected = data["selected"]

    assert selected["call"]["tool"] == "bash"
    assert selected["call"]["status"] == "ok"
    assert selected["call"]["outcome_unknown"] is False
    assert selected["call"]["observed_effects"] == ["command"]
    assert selected["trigger"]["step_id"] == "s1"
    assert selected["trigger"]["intent"] == "run the tests"
    assert selected["verdict"]["status"] == "satisfied"


def test_a_vetoed_call_is_reported_as_an_attempt_not_a_call(tmp_path: Path) -> None:
    """The veto happens before dispatch: there is no call_id and nothing ran."""

    ledger = _ledger(tmp_path)
    _start(ledger, call_id="c1")
    ledger.append(
        EventKind.POLICY_DECISION,
        EventSource.GATE,
        {"kind": "veto", "reason": "read-only mode", "scope": ["edit"]},
        step_id="s1",
    )

    data = tool_chain(ledger.read(), tool="edit")

    assert data["selected"]["call"]["status"] == "vetoed"
    assert data["selected"]["call"]["call_id"] == ""
    assert data["selected"]["decisions"][0]["reason"] == "read-only mode"
    assert "被拒" in render_chain(data) or "vetoed" in render_chain(data)


def test_a_call_without_a_receipt_is_unknown_never_success(tmp_path: Path) -> None:
    """A crash between dispatch and receipt: the call may or may not have run."""

    ledger = _ledger(tmp_path)
    _start(ledger)

    selected = tool_chain(ledger.read())["selected"]

    assert selected["call"]["status"] == "unknown"
    assert selected["call"]["outcome_unknown"] is True
    assert "可能跑过" in render_chain({"selected": selected})


def test_an_interrupted_call_with_a_reason_is_still_unknown(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    _start(ledger)
    ledger.append(
        EventKind.TOOL_INTERRUPTED,
        EventSource.RUNTIME,
        {"call_id": "c1", "tool": "bash", "outcome": "unknown", "reason": "cancelled"},
        step_id="s1",
    )

    selected = tool_chain(ledger.read())["selected"]

    assert selected["call"]["outcome_unknown"] is True
    assert selected["call"]["status"] == "unknown"
    assert selected["call"]["error"] == "cancelled"


def test_a_fact_cited_by_a_later_claim_shows_up_as_reuse(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    _start(ledger)
    _receipt(ledger)
    ledger.append(
        EventKind.CLAIM_RESOLVED,
        EventSource.GATE,
        {
            "claim_id": "claim-1",
            "status": "bound",
            "fact_ids": ["fact-1"],
            "reason": "matched a receipt",
            "candidates": [],
        },
    )

    selected = tool_chain(ledger.read())["selected"]

    assert selected["reused_by"] == [
        {"seq": selected["reused_by"][0]["seq"], "kind": "claim_resolved",
         "detail": "claim-1 → bound"}
    ]
    assert "被引用" in render_chain({"selected": selected})


def test_tool_filter_lists_every_call_of_that_tool_in_order(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    _start(ledger, call_id="c1")
    _receipt(ledger, call_id="c1")
    _start(ledger, call_id="c2")
    _receipt(ledger, call_id="c2", status="failed")

    data = tool_chain(ledger.read(), tool="bash")

    assert [row["call"]["call_id"] for row in data["rows"]] == ["c1", "c2"]
    assert [row["call"]["status"] for row in data["rows"]] == ["ok", "failed"]


def test_an_unknown_call_id_says_what_exists(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    _start(ledger)

    data = tool_chain(ledger.read(), call_id="nope")

    assert data["selected"] is None
    assert "c1" in data["calls"]
    assert "没有匹配" in data["note"]
