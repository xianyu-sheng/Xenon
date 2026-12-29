"""Plan rounds: an incomplete audit starts another round, then discloses.

The turn-level contract (#423): execution is not blocked on the first gap;
the runtime spends up to ``max_plan_rounds`` rounds on it, and only then
returns the answer with the remaining gaps visible.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from xenon.catalog.catalog import build_catalog
from xenon.catalog.gateway import LegacyToolGateway
from xenon.harness.plan import parse_plan
from xenon.kernel.contracts import (
    Budget,
    Claim,
    Finish,
    Obligation,
    PropositionKind,
    TaskPhase,
    TaskSpec,
)
from xenon.kernel.controller import VerificationController
from xenon.kernel.runtime import LoopRuntime
from xenon.kernel.strategies import LoopProfile, LoopStrategy
from xenon.ledger.store import Ledger


@pytest.mark.parametrize(
    ("case", "writes"),
    [("different", 3), ("same", 1), ("external", 2), ("baseline", 1), ("crlf", 1)],
)
def test_three_rounds_then_deliver_with_gaps(tmp_path: Path, case, writes) -> None:
    # The patch writes LF bytes on every platform. Only an exact match is a no-op.
    initial = {"baseline": b"x = 1\n", "crlf": b"x = 1\r\n"}.get(case, b"x = 0\n")
    (tmp_path / "a.py").write_bytes(initial)

    rounds = {"planner": 0}

    def planner(view):  # noqa: ANN001 - protocol shape
        rounds["planner"] += 1
        if case == "external" and rounds["planner"] == 2:
            (tmp_path / "a.py").write_text("external\n")
        return parse_plan(
            {
                "objective": "edit a.py",
                "steps": [
                    {
                        "id": 1,
                        "kind": "edit",
                        "capability": "edit",
                        "params": {
                            "files": [
                                {
                                    "path": "a.py",
                                    "content": f"x = {rounds['planner'] if case == 'different' else 1}\n",
                                }
                            ]
                        },
                        "expects": [
                            {
                                "id": "e1",
                                "kind": "file_changed",
                                "target": "a.py",
                            }
                        ],
                    }
                ],
            }
        ).proposal

    strategy = LoopStrategy(
        LoopProfile(plan=True, step_scope=True, follow_plan=True),
        actor=lambda view: Finish("done"),
        planner=planner,
    )
    catalog = build_catalog("core")
    ledger = Ledger.in_memory("rounds")
    runtime = LoopRuntime(
        catalog=catalog,
        gateway=LegacyToolGateway(specs=catalog.specs(), workspace=tmp_path),
        controller=VerificationController(),
        ledger=ledger,
        finalize=None,
    )
    spec = TaskSpec(
        task_id="rounds",
        objective="change a.py and b.py",
        workspace=str(tmp_path),
        obligations=(
            Obligation(
                id="o-a",
                kind=PropositionKind.FILE_CHANGED,
                target="a.py",
            ),
            Obligation(
                id="o-b",
                kind=PropositionKind.FILE_CHANGED,
                target="b.py",
            ),
        ),
        budget=Budget(max_plan_rounds=3, max_audit_rounds=1),
    )

    result = runtime.run(spec, strategy)

    assert rounds["planner"] == 3, "the runtime must re-plan, not finish early"
    assert result.metrics["plan_rounds"] == 3.0
    # The turn ends normally; the gaps are the label, not a stop.
    assert result.phase is TaskPhase.FINALIZED
    assert result.evidence_status.value == "partial"
    # The answer survives; the unmet b.py gap is disclosed next to it.
    assert result.answer == "done"
    assert any(item.obligation.id == "o-b" for item in result.debt)
    decisions = [
        event.payload.get("decision")
        for event in ledger.read()
        if event.kind.value == "control_decision"
    ]
    assert decisions.count("start_next_plan_round") == 2
    events = ledger.read()
    assert ledger.verify().valid
    assert sum(e.kind.value == "tool_started" for e in events) == writes
    receipts = [e for e in events if e.kind.value == "tool_receipt"]
    assert len(receipts) == writes
    if case in ("baseline", "crlf"):
        assert (tmp_path / "a.py").read_bytes() == b"x = 1\n"
        effect = receipts[0].payload["receipt"]["effects"][0]
        assert effect["changed"] is (case == "crlf")
    if case == "baseline":
        assert "reuse_verified_write" not in decisions
        assert any(item.obligation.id == "o-a" for item in result.debt)
        return
    assert decisions.count("reuse_verified_write") == 3 - writes
    for event in events:
        if event.payload.get("decision") == "reuse_verified_write":
            assert event.payload["receipt_seq"] == receipts[-1].seq < event.seq


def test_a_later_round_credits_an_earlier_write(tmp_path: Path) -> None:
    """Round 2 must see the write round 1 recorded for the same file.

    Pro run on SmartBench #26 showed one bound V2 row and two unresolved V1
    rows for one write, because plan obligations were scoped to the round
    start.  That pushes the model to edit the same file again.
    """

    (tmp_path / "a.py").write_text("x = 0\n", encoding="utf-8")
    rounds = {"planner": 0}

    def planner(view):  # noqa: ANN001 - protocol shape
        rounds["planner"] += 1
        if rounds["planner"] == 1:
            step = {
                "id": 1,
                "kind": "edit",
                "capability": "edit",
                "params": {
                    "files": [{"path": "a.py", "content": "x = 1\n"}]
                },
                "expects": [
                    {"id": "e-a", "kind": "file_changed", "target": "a.py"}
                ],
            }
        else:
            step = {
                "id": 1,
                "kind": "inspect",
                "capability": "read",
                "params": {"file_path": "a.py"},
                "targets": ["a.py"],
                "expects": [
                    {"id": "e-a", "kind": "file_changed", "target": "a.py"}
                ],
            }
        return parse_plan({"objective": "observe a.py", "steps": [step]}).proposal

    strategy = LoopStrategy(
        LoopProfile(plan=True, step_scope=True, follow_plan=True),
        actor=lambda view: Finish("done"),
        planner=planner,
    )
    catalog = build_catalog("core")
    ledger = Ledger.in_memory("credits")
    runtime = LoopRuntime(
        catalog=catalog,
        gateway=LegacyToolGateway(specs=catalog.specs(), workspace=tmp_path),
        controller=VerificationController(),
        ledger=ledger,
        finalize=None,
    )
    spec = TaskSpec(
        task_id="credits",
        objective="change a.py and b.py",
        workspace=str(tmp_path),
        obligations=(
            Obligation(
                id="o-a",
                kind=PropositionKind.FILE_CHANGED,
                target="a.py",
            ),
            Obligation(
                id="o-b",
                kind=PropositionKind.FILE_CHANGED,
                target="b.py",
            ),
        ),
        budget=Budget(max_plan_rounds=3, max_audit_rounds=1),
    )

    result = runtime.run(spec, strategy)

    assert rounds["planner"] == 3
    # The earlier write satisfied every later round's e-a; only b.py remains
    # (plus the generic "task has open debt" marker).
    assert {
        item.obligation.id
        for item in result.debt
        if item.obligation.id != "task"
    } == {"o-b"}
    verdicts = [
        event.payload
        for event in ledger.read()
        if event.kind.value == "step_verdict"
        and event.payload.get("obligation_id") == "e-a"
    ]
    assert verdicts and all(
        item.get("status") == "satisfied" for item in verdicts
    ), verdicts


def test_an_unverifiable_only_gap_does_not_spend_another_plan_round(
    tmp_path: Path,
) -> None:
    """A semantic claim cannot be fixed by re-running the same plan.

    Measured refactor run: the finish carried a requirement_met claim, the
    audit abstained (no deterministic binder), and the runtime re-planned the
    whole task twice — re-reading files, re-applying the same patch and
    re-running the same test.  Only *violated* gaps justify a new round.
    """

    (tmp_path / "a.py").write_text("x = 0\n", encoding="utf-8")
    rounds = {"planner": 0}

    def planner(view):  # noqa: ANN001 - protocol shape
        rounds["planner"] += 1
        return parse_plan(
            {
                "objective": "explain a.py",
                "steps": [
                    {
                        "id": 1,
                        "kind": "inspect",
                        "capability": "read",
                        "params": {"file_path": "a.py"},
                        "targets": ["a.py"],
                        "expects": [],
                    }
                ],
            }
        ).proposal

    strategy = LoopStrategy(
        LoopProfile(plan=True, step_scope=True, follow_plan=True),
        actor=lambda view: Finish(
            "done",
            (
                Claim(
                    id="req",
                    kind=PropositionKind.REQUIREMENT_MET,
                    target="a.py",
                ),
            ),
        ),
        planner=planner,
    )
    catalog = build_catalog("core")
    ledger = Ledger.in_memory("unverifiable")
    runtime = LoopRuntime(
        catalog=catalog,
        gateway=LegacyToolGateway(specs=catalog.specs(), workspace=tmp_path),
        controller=VerificationController(),
        ledger=ledger,
        finalize=None,
    )
    spec = TaskSpec(
        task_id="unverifiable",
        objective="explain a.py",
        workspace=str(tmp_path),
        budget=Budget(max_plan_rounds=3, max_audit_rounds=1),
    )

    result = runtime.run(spec, strategy)

    assert rounds["planner"] == 1
    assert result.phase is TaskPhase.FINALIZED
    assert result.answer == "done"
    assert any(item.obligation.id == "req" for item in result.debt)


@pytest.mark.parametrize("mode", ["explicit", "implicit", "wrong_file"])
def test_a_replan_with_new_ids_retires_stale_plan_debt(tmp_path: Path, mode) -> None:
    """A re-plan supersedes the old plan's own obligations and their debt.

    Real refactor run: the first plan read files and re-planned before editing,
    so its ``file_changed`` obligations opened "no changed file fact" debt under
    ids e6a/e6b/e6c.  The second plan performed the edit under *new* ids
    (e1/e2/e3), but the first plan's debt stayed open and blocked delivery.
    A newer plan must retire the old plan's open debt; spec (USER) obligations
    survive untouched.
    """

    (tmp_path / "a.py").write_text("x = 0\n", encoding="utf-8")
    rounds = {"planner": 0}

    def planner(view):  # noqa: ANN001 - protocol shape
        rounds["planner"] += 1
        if rounds["planner"] == 1:
            # Round 1 edits a.py but promises b.py: the write cannot prove the
            # promise, so "no changed file fact" debt opens for e-old.
            path, obligation_id = "a.py", "e-old"
        else:
            # Round 2 edits b.py and promises b.py under a NEW id.
            path = "c.py" if mode == "wrong_file" else "b.py"
            obligation_id = "e-new"
        return parse_plan(
            {
                "objective": "change b.py",
                "steps": [
                    {
                        "id": 2 if mode == "implicit" and rounds["planner"] > 1 else 1,
                        "kind": "edit",
                        "capability": "edit",
                        "targets": [] if mode == "explicit" else [
                            "b.py" if rounds["planner"] == 1 else path
                        ],
                        "params": {
                            "files": [{"path": path, "content": "x = 1\n"}]
                        },
                        "expects": [] if mode != "explicit" else [
                            {
                                "id": obligation_id,
                                "kind": "file_changed",
                                "target": "b.py",
                            }
                        ],
                    }
                ],
            }
        ).proposal

    strategy = LoopStrategy(
        LoopProfile(plan=True, step_scope=True, follow_plan=True),
        actor=lambda view: Finish("done"),
        planner=planner,
    )
    catalog = build_catalog("core")
    ledger = Ledger.in_memory("replan-ids")
    runtime = LoopRuntime(
        catalog=catalog,
        gateway=LegacyToolGateway(specs=catalog.specs(), workspace=tmp_path),
        controller=VerificationController(),
        ledger=ledger,
        finalize=None,
    )
    spec = TaskSpec(
        task_id="replan-ids",
        objective="change b.py",
        workspace=str(tmp_path),
        # One USER-sourced obligation that round 2 also satisfies, as the
        # negative control: it must NOT be retired by a re-plan.
        obligations=(
            Obligation(
                id="o-b",
                kind=PropositionKind.FILE_CHANGED,
                target="b.py",
            ),
        ),
        budget=Budget(max_plan_rounds=3, max_audit_rounds=1),
    )

    result = runtime.run(spec, strategy)

    prior = "e-old" if mode == "explicit" else "step-1-file-changed"
    if mode == "wrong_file":
        assert (tmp_path / "c.py").exists()
        assert any(
            d.obligation.id == prior and d.obligation.target == "b.py"
            for d in result.debt
        )
        return
    assert rounds["planner"] == 2, "round 2 must edit b.py and satisfy the gap"
    assert result.phase is TaskPhase.FINALIZED
    # e-old (round 1 plan debt) is retired by round 2's write; o-b and e-new
    # are satisfied.
    assert not result.debt, result.debt
    assert (tmp_path / "b.py").exists()
    closed = [
        event.payload
        for event in ledger.read()
        if event.kind.value == "debt_closed"
        and event.payload.get("obligation_id") == prior
    ]
    # e-old was *carried forward* (still unmet when round 2 re-planned), then
    # closed by the fact round 2 produced — not blindly retired at re-plan time.
    assert closed and closed[0].get("reason") == "verified by a later fact"


@pytest.mark.parametrize("reuse_id", [False, True])
def test_a_replan_that_drops_an_unmet_obligation_still_discloses_it(
    tmp_path: Path, reuse_id: bool,
) -> None:
    """#462: a re-plan must not erase an obligation it stops promising.

    Round 1 promises e1 (a.py) and e2 (b.py) but only edits a.py, so e2 opens
    "no changed file fact" debt.  Round 2 narrows scope to a.py only — dropping
    e2 — and delivers everything it now promises.  The dropped e2 must still
    block: the final answer is PARTIAL with e2 disclosed, never a hollow
    ``verified``.
    """

    (tmp_path / "a.py").write_text("x = 0\n", encoding="utf-8")

    rounds = {"planner": 0}

    def planner(view):  # noqa: ANN001 - protocol shape
        rounds["planner"] += 1
        if rounds["planner"] == 1:
            expects = [
                {"id": "e1", "kind": "file_changed", "target": "a.py"},
                {"id": "e2", "kind": "file_changed", "target": "b.py"},
            ]
        else:
            # Reusing e2 for a different target must not retire the original debt.
            expects = [
                {
                    "id": "e2" if reuse_id else f"e-new-{rounds['planner']}",
                    "kind": "file_changed",
                    "target": "a.py",
                }
            ]
        return parse_plan(
            {
                "objective": "change a.py",
                "steps": [
                    {
                        "id": 1,
                        "kind": "edit",
                        "capability": "edit",
                        "params": {
                            "files": [
                                {
                                    "path": "a.py",
                                    "content": f"x = {rounds['planner']}\n",
                                }
                            ]
                        },
                        "expects": expects,
                    }
                ],
            }
        ).proposal

    strategy = LoopStrategy(
        LoopProfile(plan=True, step_scope=True, follow_plan=True),
        actor=lambda view: Finish("done"),
        planner=planner,
    )
    catalog = build_catalog("core")
    ledger = Ledger.in_memory("dropped-obligation")
    runtime = LoopRuntime(
        catalog=catalog,
        gateway=LegacyToolGateway(specs=catalog.specs(), workspace=tmp_path),
        controller=VerificationController(),
        ledger=ledger,
        finalize=None,
    )
    spec = TaskSpec(
        task_id="dropped-obligation",
        objective="repair both modules" if reuse_id else "change a.py and b.py",
        workspace=str(tmp_path),
        budget=Budget(max_plan_rounds=3, max_audit_rounds=1),
    )

    result = runtime.run(spec, strategy)

    assert rounds["planner"] == 3, "the dropped e2 keeps the audit blocking"
    assert result.phase is TaskPhase.FINALIZED
    assert result.evidence_status.value == "partial", (
        "a dropped-but-unmet obligation must not deliver `verified`"
    )
    assert any(item.obligation.id == "e2" and item.obligation.target == "b.py" for item in result.debt), (
        "e2 must survive the re-plan as disclosed debt"
    )


def test_a_dropped_file_created_is_retired_when_the_file_was_changed(
    tmp_path: Path,
) -> None:
    """#520: a re-scope from "create" to "edit" is not permanent debt.

    Round 1 promises to *create* ``a.py`` but actually edits the existing file,
    so "no created file fact" can never close.  A later plan that drops the
    ``file_created`` promise (because it legitimately switched to editing) must
    retire it as satisfied-by-change — otherwise the run is labelled
    ``partial`` for a task it completed, with debt nothing can ever close.
    """

    (tmp_path / "a.py").write_text("x = 0\n", encoding="utf-8")

    rounds = {"planner": 0}

    def planner(view):  # noqa: ANN001 - protocol shape
        rounds["planner"] += 1
        if rounds["planner"] == 1:
            # Round 1 edits a.py and mis-promises it as a *creation*, plus a
            # b.py change it never performs (the gap that forces the re-plan).
            expects = [
                {"id": "e-create", "kind": "file_created", "target": "a.py"},
                {"id": "e-b", "kind": "file_changed", "target": "b.py"},
            ]
        else:
            # Later rounds narrow to editing a.py; both round-1 promises drop.
            expects = [
                {
                    "id": f"e-a-{rounds['planner']}",
                    "kind": "file_changed",
                    "target": "a.py",
                }
            ]
        return parse_plan(
            {
                "objective": "change a.py",
                "steps": [
                    {
                        "id": 1,
                        "kind": "edit",
                        "capability": "edit",
                        "params": {
                            "files": [
                                {
                                    "path": "a.py",
                                    "content": f"x = {rounds['planner']}\n",
                                }
                            ]
                        },
                        "expects": expects,
                    }
                ],
            }
        ).proposal

    strategy = LoopStrategy(
        LoopProfile(plan=True, step_scope=True, follow_plan=True),
        actor=lambda view: Finish("done"),
        planner=planner,
    )
    catalog = build_catalog("core")
    ledger = Ledger.in_memory("create-retired")
    runtime = LoopRuntime(
        catalog=catalog,
        gateway=LegacyToolGateway(specs=catalog.specs(), workspace=tmp_path),
        controller=VerificationController(),
        ledger=ledger,
        finalize=None,
    )
    spec = TaskSpec(
        task_id="create-retired",
        objective="change a.py",
        workspace=str(tmp_path),
        budget=Budget(max_plan_rounds=3, max_audit_rounds=1),
    )

    result = runtime.run(spec, strategy)

    debt_ids = {item.obligation.id for item in result.debt}
    assert "e-create" not in debt_ids, (
        "a superseded file_created satisfied by a later change must be retired"
    )
    # The genuinely-unmet b.py gap still keeps the run honest.
    assert result.evidence_status.value == "partial"
    assert "e-b" in debt_ids, (
        "the dropped-but-unmet file_changed gap must still be disclosed"
    )
    b_debt = next(item for item in result.debt if item.obligation.id == "e-b")
    assert b_debt.reason == "no changed file fact", (
        "a carried-forward gap must disclose its current blocker, not the "
        "'carried from an earlier plan round' provenance marker (#462)"
    )
    assert b_debt.acceptable is False, (
        "a carried-forward gap that is still unmet is a hard failure, not a "
        "soft acceptable gap"
    )


def test_write_probe_only_accepts_plain_local_replacements(tmp_path):
    from unittest.mock import Mock

    from xenon.kernel.contracts import ToolCall

    gateway = LegacyToolGateway(workspace=tmp_path)
    target = tmp_path / "file"
    target.write_text("one")

    def write(path):
        return ToolCall("apply_patch", {"files": [{"path": path, "content": "one"}]})

    assert gateway.matching_write(write("file"), "file")
    for path in ("../file", "missing", str(target), "bad\0name"):
        assert gateway.matching_write(write(path), path) is None
    assert gateway.matching_write(write("file"), "other") is None
    for files in ([], [{}], [{"path": "file", "content": "two"}]):
        assert (
            gateway.matching_write(ToolCall("apply_patch", {"files": files}), "file")
            is None
        )
    for kwargs in ({"executor": Mock()}, {"runtime": Mock()}, {"policy": Mock()}):
        custom = LegacyToolGateway(workspace=tmp_path, **kwargs)
        assert custom.matching_write(write("file"), "file") is None


def test_write_probe_checks_each_parent_for_links(tmp_path, monkeypatch):
    from xenon.kernel.contracts import ToolCall

    parent = tmp_path / "parent"
    parent.mkdir()
    (parent / "file").write_text("one")
    gateway = LegacyToolGateway(workspace=tmp_path)
    path = "parent/file"
    call = ToolCall("apply_patch", {"files": [{"path": path, "content": "one"}]})
    assert gateway.matching_write(call, path)
    monkeypatch.setattr(Path, "is_symlink", lambda self: self == parent)
    assert gateway.matching_write(call, path) is None


def test_write_probe_refuses_symlink_even_when_content_matches(tmp_path):
    from tests.platform_utils import symlink_or_skip
    from xenon.kernel.contracts import ToolCall

    target = tmp_path / "file"
    target.write_text("one")
    symlink_or_skip(tmp_path / "link", target)
    call = ToolCall("apply_patch", {"files": [{"path": "link", "content": "one"}]})
    assert LegacyToolGateway(workspace=tmp_path).matching_write(call, "link") is None
