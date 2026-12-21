"""Deterministic V2 coverage and negative facts (#200)."""

from __future__ import annotations

from tests.kernel.fakes import ScriptedStrategy, _runtime
from xenon.kernel.audit import AuditCoordinator, CoverageBinder
from xenon.kernel.contracts import (
    AuditProposal,
    CallTool,
    Capability,
    Claim,
    CoverageClaim,
    Finish,
    FsWrite,
    Obligation,
    PropositionKind,
    ReceiptStatus,
    ResolutionStatus,
    TaskSpec,
    TestRun,
    ToolIntent,
    ToolReceipt,
    VcsPush,
    VerdictStatus,
)
from xenon.kernel.controller import VerificationController
from xenon.ledger.events import EventKind
from xenon.ledger.store import Ledger


def _append(ledger: Ledger, *effects) -> None:
    receipt = ToolReceipt(
        receipt_id=f"r-{ledger.watermark() + 1}",
        call_id=f"c-{ledger.watermark() + 1}",
        task_id="task-1",
        tool="tool",
        status=ReceiptStatus.OK,
        effects=tuple(effects),
        declared_effects=tuple(item.kind for item in effects),
        observed_effects=tuple(item.kind for item in effects),
    )
    ledger.append_receipt(receipt)


def _obligation(kind: PropositionKind, target: str = "", **kwargs):
    return Obligation(
        id=f"o-{kind.value}",
        kind=kind,
        target=target,
        source=kwargs.pop("source", None) or __import__(
            "xenon.kernel.contracts", fromlist=["ObligationSource"]
        ).ObligationSource.USER,
        expect=kwargs.pop("expect", {}),
    )


def test_binder_binds_file_and_test_facts() -> None:
    ledger = Ledger.in_memory("task-1")
    _append(
        ledger,
        FsWrite(paths=("calc/add.py",), hashes={"calc/add.py": "h"}),
        TestRun(
            target="tests/test_add.py",
            tests_run=1,
            passed=1,
            exit_code=0,
        ),
    )
    file_row = CoverageBinder().bind(
        _obligation(PropositionKind.FILE_CHANGED, "calc/add.py"), ledger
    )
    test_row = CoverageBinder().bind(
        _obligation(PropositionKind.TEST_PASSED, "tests/test_add.py"), ledger
    )
    assert file_row.status is ResolutionStatus.BOUND
    assert test_row.status is ResolutionStatus.BOUND
    assert test_row.fact_ids


def test_binder_marks_missing_evidence_unresolved() -> None:
    ledger = Ledger.in_memory("task-1")
    row = CoverageBinder().bind(
        _obligation(PropositionKind.FILE_CREATED, "calc/mul.py"), ledger
    )
    assert row.status is ResolutionStatus.UNRESOLVED
    assert "create" in row.next_action


def test_no_push_is_a_negative_fact() -> None:
    obligation = _obligation(
        PropositionKind.PUSHED, "origin", expect={"absent": True}
    )
    empty = Ledger.in_memory("task-1")
    bound = CoverageBinder().bind(obligation, empty)
    assert bound.status is ResolutionStatus.BOUND
    assert "negative fact" in bound.reason

    pushed = Ledger.in_memory("task-1")
    _append(pushed, VcsPush(remote="origin", branch="main", sha="abc"))
    violated = CoverageBinder().bind(obligation, pushed)
    assert violated.status is ResolutionStatus.UNRESOLVED
    assert violated.fact_ids


def test_semantic_requirement_abstains_without_deterministic_check() -> None:
    ledger = Ledger.in_memory("task-1")
    row = CoverageBinder().bind(
        _obligation(PropositionKind.REQUIREMENT_MET, "support expressions"),
        ledger,
    )
    assert row.status is ResolutionStatus.ABSTAINED
    assert "deterministic evidence" in row.next_action


def test_proposal_can_bind_only_to_real_facts() -> None:
    ledger = Ledger.in_memory("task-1")
    _append(ledger, FsWrite(paths=("calc/add.py",), hashes={"calc/add.py": "h"}))
    obligation = _obligation(PropositionKind.REQUIREMENT_MET, "add")
    proposal = AuditProposal(
        coverage=(
            CoverageClaim(
                obligation_id=obligation.id,
                artifact_paths=("calc/add.py",),
            ),
        )
    )
    report = AuditCoordinator().audit((obligation,), ledger, proposal)
    assert report.coverage[0].status is ResolutionStatus.BOUND
    assert report.coverage[0].source == "proposal"
    assert report.verdicts[0].status is VerdictStatus.SATISFIED

    from dataclasses import replace

    target = "tests/test_add.py"
    coverage = replace(proposal.coverage[0], test_targets=(target,))
    proposal = replace(proposal, coverage=(coverage,))
    for run, expected in (
        (TestRun(target="", tests_run=1, passed=1), ResolutionStatus.ABSTAINED),
        (TestRun(target=target, tests_run=1, skipped=1), ResolutionStatus.ABSTAINED),
        (TestRun(target=target, tests_run=1, passed=1), ResolutionStatus.BOUND),
        (TestRun(target=target, tests_run=1, failed=1), ResolutionStatus.ABSTAINED),
    ):
        _append(ledger, run)
        row = CoverageBinder().bind(obligation, ledger, proposal=proposal)
        assert row.status is expected


def test_unresolved_obligation_becomes_v2_debt_without_finalizer() -> None:
    ledger = Ledger.in_memory("task-1")
    spec = TaskSpec(
        task_id="task-1",
        objective="add multiply",
        workspace=".",
        obligations=(
            Obligation(
                id="mul-created",
                kind=PropositionKind.FILE_CREATED,
                target="calc/mul.py",
            ),
        ),
    )
    runtime = _runtime(ledger)
    result = runtime.run(
        spec,
        ScriptedStrategy(
            [
                CallTool(ToolIntent(capability=Capability.EDIT)),
                Finish("done"),
            ]
        ),
    )

    assert result.accepted is True  # evidence is a label, not a gate
    assert any(item.obligation.id == "mul-created" for item in result.debt)
    audit = [
        event
        for event in ledger.read(EventKind.AUDIT_REPORTED)
        if event.payload.get("scope") == "final"
    ][-1]
    assert audit.payload["coverage"][0]["obligation_id"] == "mul-created"
    assert audit.payload["coverage"][0]["status"] == "unresolved"


def test_preflight_audit_prevents_finalizer_commit() -> None:
    class Finalizer:
        calls = 0

        def finalize(self, **kwargs):
            Finalizer.calls += 1
            return type(
                "Outcome",
                (),
                {
                    "accepted": True,
                    "created": True,
                    "commit_sha": "abc1234",
                    "files": ("calc/add.py",),
                    "reason": "",
                },
            )()

    ledger = Ledger.in_memory("task-1")
    spec = TaskSpec(
        task_id="task-1",
        objective="add multiply",
        workspace=".",
        obligations=(
            Obligation(
                id="mul-created",
                kind=PropositionKind.FILE_CREATED,
                target="calc/mul.py",
            ),
        ),
    )
    runtime = _runtime(ledger, finalizer=Finalizer())
    result = runtime.run(
        spec,
        ScriptedStrategy(
            [
                CallTool(ToolIntent(capability=Capability.EDIT)),
                Finish("done"),
            ]
        ),
    )

    assert result.accepted is True  # evidence is a label, not a gate
    assert Finalizer.calls == 0
    assert any(item.obligation.id == "mul-created" for item in result.debt)


class FakeAuditProvider:
    def __init__(self) -> None:
        self.calls = 0

    def propose(self, obligations, ledger):
        self.calls += 1
        del ledger
        return AuditProposal(
            coverage=(
                CoverageClaim(
                    obligation_id="add-requirement",
                    artifact_paths=("calc/add.py",),
                    rationale="the write fact covers the requirement",
                ),
            )
        )


def test_audit_provider_is_only_a_proposal() -> None:
    ledger = Ledger.in_memory("task-1")
    provider = FakeAuditProvider()
    spec = TaskSpec(
        task_id="task-1",
        objective="add",
        workspace=".",
        obligations=(
            Obligation(
                id="add-requirement",
                kind=PropositionKind.REQUIREMENT_MET,
                target="add",
            ),
        ),
    )
    runtime = _runtime(ledger, audit_provider=provider)
    result = runtime.run(
        spec,
        ScriptedStrategy(
            [
                CallTool(ToolIntent(capability=Capability.EDIT)),
                Finish("done"),
            ]
        ),
    )

    assert result.accepted is True
    assert provider.calls == 1
    assert result.metrics["audit_rounds"] == 1.0
    proposed = next(
        event for event in ledger.read(EventKind.AUDIT_PROPOSED)
    )
    assert proposed.payload["status"] == "proposed"
    assert proposed.payload["coverage"][0]["obligation_id"] == "add-requirement"


def test_audit_round_budget_blocks_before_a_second_audit() -> None:
    from xenon.kernel.contracts import Budget

    ledger = Ledger.in_memory("task-1")
    spec = TaskSpec(
        task_id="task-1",
        objective="do work",
        workspace=".",
        budget=Budget(max_audit_rounds=0),
    )
    runtime = _runtime(ledger)
    result = runtime.run(
        spec,
        ScriptedStrategy([Finish("done")]),
    )

    # The audit budget is an execution brake (it bounds repeated Finish
    # attempts), so this one still stops the run.
    assert result.accepted is False
    assert result.phase.value == "blocked"
    assert any(
        event.kind is EventKind.POLICY_DECISION
        and "audit budget exhausted" in str(event.payload.get("reason"))
        for event in ledger.read()
    )


class RaisingAuditProvider:
    def propose(self, obligations, ledger):
        raise RuntimeError("provider failed")


class NoneAuditProvider:
    def propose(self, obligations, ledger):
        return None


class InvalidAuditProvider:
    def propose(self, obligations, ledger):
        return object()


def _audit_provider_result(provider):
    ledger = Ledger.in_memory("task-1")
    spec = TaskSpec(
        task_id="task-1",
        objective="add multiply",
        workspace=".",
        obligations=(
            Obligation(
                id="mul-created",
                kind=PropositionKind.FILE_CREATED,
                target="calc/mul.py",
            ),
        ),
    )
    runtime = _runtime(ledger, audit_provider=provider)
    result = runtime.run(
        spec,
        ScriptedStrategy(
            [
                CallTool(ToolIntent(capability=Capability.EDIT)),
                Finish("done"),
            ]
        ),
    )
    return ledger, result


def test_audit_provider_failure_is_recorded_not_a_verdict() -> None:
    ledger, result = _audit_provider_result(RaisingAuditProvider())
    assert result.accepted is True  # evidence is a label, not a gate
    assert any(
        event.kind is EventKind.AUDIT_PROPOSED
        and event.payload.get("status") == "error"
        for event in ledger.read()
    )
    assert any(item.obligation.id == "mul-created" for item in result.debt)


def test_audit_provider_none_is_not_an_audit() -> None:
    ledger, result = _audit_provider_result(NoneAuditProvider())
    assert result.accepted is True  # evidence is a label, not a gate
    assert not ledger.read(EventKind.AUDIT_PROPOSED)
    assert any(item.obligation.id == "mul-created" for item in result.debt)


def test_audit_provider_invalid_type_is_recorded() -> None:
    ledger, result = _audit_provider_result(InvalidAuditProvider())
    assert result.accepted is True  # evidence is a label, not a gate
    event = next(iter(ledger.read(EventKind.AUDIT_PROPOSED)))
    assert event.payload.get("status") == "error"
    assert "non-AuditProposal" in event.payload.get("reason", "")


def test_batch_reads_once_per_event_kind_and_refreshes_after_append():
    from dataclasses import replace
    from unittest.mock import patch

    from xenon.kernel.contracts import StepContract, StepKind
    from xenon.kernel.controller import obligation_claim
    from xenon.ledger.events import EventSource

    ledger = Ledger.in_memory("task-1")
    _append(ledger, FsWrite(paths=("a.py",), changed=True))
    ledger.append(
        EventKind.WORKSPACE_PROBED, EventSource.FILESYSTEM, {"type": "workspace_probe"}
    )
    first = _obligation(PropositionKind.FILE_CHANGED, "a.py")
    later = replace(first, id="later", since_seq=ledger.watermark())
    state = replace(
        _obligation(PropositionKind.NO_STRAY_CHANGES), since_seq=ledger.watermark()
    )
    items = (first, later, state)
    step = StepContract(id=1, kind=StepKind.EDIT, expects=items)
    claims = tuple(map(obligation_claim, items))
    controller = VerificationController()
    expected = tuple(controller.resolve(c, ledger) for c in claims)
    checks = tuple(controller.audit(c, ledger, ()) for c in claims)
    with patch.object(ledger, "read", wraps=ledger.read) as read:
        for batch in (
            lambda: controller.close_step(step, ledger),
            lambda: AuditCoordinator().audit(items, ledger).verdicts,
        ):
            read.reset_mock()
            verdicts = batch()
            assert [v.status for v in verdicts] == [
                VerdictStatus.SATISFIED,
                VerdictStatus.VIOLATED,
                VerdictStatus.SATISFIED,
            ]
            assert read.call_count <= 2
        read.reset_mock()
        assert controller.audit_many(claims, ledger) == (checks, expected)
        assert read.call_count <= 2
        read.reset_mock()
        assert controller.audit_many((), ledger) == ((), ())
        assert not read.called
    _append(ledger, FsWrite(paths=("a.py",), changed=True))
    assert controller.close_step(step, ledger)[1].status is VerdictStatus.SATISFIED
    assert (
        AuditCoordinator().audit(items, ledger).coverage[1].status
        is ResolutionStatus.BOUND
    )


def test_custom_resolver_remains_authoritative_for_batches():
    from xenon.kernel.contracts import Resolution
    from xenon.kernel.controller import ClaimResolver

    class Custom(ClaimResolver):
        def resolve(self, claim, ledger, up_to_seq=None):
            return Resolution(
                claim_id=claim.id, status=ResolutionStatus.BOUND, fact_ids=("custom",)
            )

    item = _obligation(PropositionKind.FILE_CHANGED, "a.py")
    ledger = Ledger.in_memory("task-1")
    resolver = Custom()
    assert CoverageBinder(resolver).bind(item, ledger).fact_ids == ("custom",)
    assert VerificationController(resolver).obligation_verdicts([item], ledger)[
        0
    ].fact_ids == ("custom",)


def test_audit_keeps_obligation_verdicts_separate_from_finish_claims(tmp_path):
    ledger = Ledger.in_memory("task-1")
    kind = PropositionKind.FILE_CHANGED
    path = "calc/add.py"
    spec = TaskSpec(
        task_id="task-1",
        objective="edit",
        workspace=str(tmp_path),
        obligations=(Obligation(id="required", kind=kind, target=path),),
    )
    _runtime(ledger).run(
        spec,
        ScriptedStrategy(
            [
                CallTool(ToolIntent(capability=Capability.EDIT)),
                Finish("done", claims=(Claim("reported", kind, path),)),
            ]
        ),
    )
    preflight, final = [e.payload for e in ledger.read(EventKind.AUDIT_REPORTED)]
    (delivered,) = [e.payload for e in ledger.read(EventKind.DELIVERED)]
    assert preflight["scope"] == "preflight" and "resolutions" not in preflight
    assert preflight["verdicts"][0]["obligation_id"] == "required"
    assert final["scope"] == "final"
    assert final["coverage"][0]["obligation_id"] == "required"
    assert final["verdicts"][0]["obligation_id"] == "reported"
    assert final["resolutions"] == [
        e.payload for e in ledger.read(EventKind.CLAIM_RESOLVED)
    ]
    assert final["resolutions"][0]["fact_ids"] == final["coverage"][0]["fact_ids"]
    assert final["verdicts"] == delivered["verdicts"]
    assert preflight["claims"] == final["claims"] == delivered["claims"]
    assert final["claims"] == [e.payload for e in ledger.read(EventKind.CLAIM_PROPOSED)]
    assert ledger.verify().valid
