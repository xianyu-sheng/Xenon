"""Plan step lifecycle and Finish fail-closed tests (#198)."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest

from tests.kernel.fakes import (
    FakeCatalog,
    FakeGateway,
    ScriptedStrategy,
    _calc_spec,
    _runtime,
)
from xenon.kernel.contracts import (
    Budget,
    CallTool,
    Capability,
    Claim,
    ClaimSource,
    EffectKind,
    Finish,
    Obligation,
    ObligationSource,
    PlanProposal,
    PropositionKind,
    ReceiptStatus,
    ResolutionStatus,
    StepContract,
    StepKind,
    SubmitPlan,
    TaskMode,
    TaskPhase,
    TaskSpec,
    TestRun,
    ToolIntent,
    ToolReceipt,
    Verdict,
    VerdictStatus,
    VerificationStage,
    WriteScope,
)
from xenon.kernel.controller import VerificationController
from xenon.kernel.runtime import LoopRuntime
from xenon.kernel.strategies import LoopProfile, LoopStrategy
from xenon.ledger.events import EventKind, EventSource, canonical_json
from xenon.ledger.store import Ledger


def _follow(plan: PlanProposal) -> LoopStrategy:
    """Plan plus deterministic step execution (the old PlanFirst shape)."""

    return LoopStrategy(
        LoopProfile(plan=True, step_scope=True, follow_plan=True),
        actor=lambda view: Finish("completed"),
        planner=lambda view: plan,
    )


_PROFILE_FIELDS = frozenset(
    {"step_calls", "step_reflect", "reflect_rounds", "reflect_calls"}
)


def _react(plan: PlanProposal, actor, **kwargs) -> LoopStrategy:
    """Plan plus a bounded per-step sub-loop (the old PlanReact shape)."""

    planner = plan if callable(plan) else (lambda view: plan)
    profile_keys = {k: v for k, v in kwargs.items() if k in _PROFILE_FIELDS}
    providers = {k: v for k, v in kwargs.items() if k not in _PROFILE_FIELDS}
    plan_reviewer = providers.pop("plan_reviewer", None)
    step_reviewer = providers.pop("step_reviewer", None)
    if plan_reviewer is not None:
        profile_keys["plan_review"] = True
    if step_reviewer is not None:
        profile_keys["step_reflect"] = True
    return LoopStrategy(
        LoopProfile(plan=True, step_scope=True, **profile_keys),
        actor=lambda view: Finish("completed"),
        step_actor=actor,
        planner=planner,
        plan_reviewer=plan_reviewer,
        step_reviewer=step_reviewer,
        **providers,
    )


class CountingGateway(FakeGateway):
    def __init__(self) -> None:
        self.calls = 0

    def execute(self, call, services) -> ToolReceipt:
        self.calls += 1
        return super().execute(call, services)


class FakeFinalizer:
    def __init__(self) -> None:
        self.calls = 0

    def finalize(self, **kwargs):
        self.calls += 1
        del kwargs
        return type(
            "Outcome",
            (),
            {
                "accepted": True,
                "created": True,
                "commit_sha": "def5678",
                "files": ("calc/add.py",),
                "reason": "",
            },
        )()


class AlwaysFailingGateway:
    def __init__(self) -> None:
        self.calls = 0

    def execute(self, call, services) -> ToolReceipt:
        self.calls += 1
        effect = TestRun(
            target="tests/test_calc.py",
            tests_run=1,
            passed=0,
            failed=1,
            exit_code=1,
        )
        return ToolReceipt(
            receipt_id=f"always-fail-{self.calls}",
            call_id=f"always-fail-call-{self.calls}",
            task_id="task-1",
            tool=call.spec_name,
            status=ReceiptStatus.OK,
            effects=(effect,),
            declared_effects=(EffectKind.TEST_RUN,),
            observed_effects=(EffectKind.TEST_RUN,),
        )


class FlakyGateway:
    def __init__(self) -> None:
        self.calls = 0

    def execute(self, call, services) -> ToolReceipt:
        self.calls += 1
        passing = self.calls > 1
        effect = TestRun(
            target="tests/test_calc.py",
            tests_run=1,
            passed=1 if passing else 0,
            failed=0 if passing else 1,
            exit_code=0 if passing else 1,
        )
        return ToolReceipt(
            receipt_id=f"flaky-{self.calls}",
            call_id=f"flaky-call-{self.calls}",
            task_id="task-1",
            tool=call.spec_name,
            status=ReceiptStatus.OK,
            effects=(effect,),
            declared_effects=(EffectKind.TEST_RUN,),
            observed_effects=(EffectKind.TEST_RUN,),
        )


def _plan() -> PlanProposal:
    return PlanProposal(
        analysis="edit, verify, record",
        steps=(
            StepContract(
                id=1,
                kind=StepKind.EDIT,
                intent=ToolIntent(capability=Capability.EDIT),
                targets=("calc/add.py",),
                expects=(
                    Obligation(
                        id="edit-1",
                        kind=PropositionKind.FILE_CHANGED,
                        target="calc/add.py",
                        source=ObligationSource.PLAN,
                    ),
                ),
            ),
            StepContract(
                id=2,
                kind=StepKind.VERIFY,
                intent=ToolIntent(capability=Capability.VERIFY),
                targets=("tests/test_calc.py",),
                expects=(
                    Obligation(
                        id="test-1",
                        kind=PropositionKind.TEST_PASSED,
                        target="tests/test_calc.py",
                        source=ObligationSource.PLAN,
                    ),
                ),
            ),
            StepContract(
                id=3,
                kind=StepKind.COMMIT,
                intent=ToolIntent(capability=Capability.VCS),
                expects=(
                    Obligation(
                        id="commit-1",
                        kind=PropositionKind.COMMIT_CREATED,
                        source=ObligationSource.PLAN,
                    ),
                ),
            ),
        ),
    )


def _verify_plan() -> PlanProposal:
    return PlanProposal(
        steps=(
            StepContract(
                id=1,
                kind=StepKind.VERIFY,
                intent=ToolIntent(capability=Capability.VERIFY),
                expects=(
                    Obligation(
                        id="bounded-test",
                        kind=PropositionKind.TEST_PASSED,
                        target="tests/test_calc.py",
                        source=ObligationSource.PLAN,
                    ),
                ),
            ),
        )
    )


def test_repair_budget_blocks_after_configured_attempts() -> None:
    ledger = Ledger.in_memory("task-1")
    gateway = AlwaysFailingGateway()
    runtime = LoopRuntime(
        catalog=FakeCatalog(),
        gateway=gateway,
        controller=VerificationController(),
        ledger=ledger,
    )
    spec = TaskSpec(
        task_id="task-1",
        objective="fix",
        workspace=".",
        budget=Budget(
            max_steps=20, max_repair_attempts=2, max_plan_rounds=1
        ),
    )

    result = runtime.run(spec, _follow(_verify_plan()))

    # A stuck step is released and the turn ends normally; the gap is a label.
    assert result.accepted is True
    assert result.evidence_status.value == "partial"
    assert gateway.calls == 3
    assert result.debt[0].attempts == 3
    assert any(
        event.kind is EventKind.CONTROL_DECISION
        and event.payload.get("decision") == "release_step_with_gaps"
        and "repair budget exhausted" in str(event.payload.get("reason"))
        for event in ledger.read()
    )
    assert result.metrics["repair_attempts"] == 3.0


def test_zero_repair_budget_blocks_on_first_failure() -> None:
    ledger = Ledger.in_memory("task-1")
    gateway = AlwaysFailingGateway()
    runtime = LoopRuntime(
        catalog=FakeCatalog(),
        gateway=gateway,
        controller=VerificationController(),
        ledger=ledger,
    )
    spec = TaskSpec(
        task_id="task-1",
        objective="fix",
        workspace=".",
        budget=Budget(max_steps=20, max_repair_attempts=0, max_plan_rounds=1),
    )

    result = runtime.run(spec, _follow(_verify_plan()))

    assert result.accepted is True
    assert result.evidence_status.value == "partial"
    assert gateway.calls == 1


def test_replan_budget_blocks_on_invalid_plan() -> None:
    ledger = Ledger.in_memory("task-1")
    first = StepContract(
        id=1,
        kind=StepKind.EDIT,
        intent=ToolIntent(capability=Capability.EDIT),
        depends_on=(2,),
    )
    second = StepContract(
        id=2,
        kind=StepKind.VERIFY,
        intent=ToolIntent(capability=Capability.VERIFY),
        depends_on=(1,),
    )
    spec = TaskSpec(
        task_id="task-1",
        objective="fix",
        workspace=".",
        budget=Budget(max_steps=20, max_replans=0),
    )
    result = _runtime(ledger).run(
        spec,
        ScriptedStrategy(
            [SubmitPlan(PlanProposal(steps=(first, second))), Finish("done")]
        ),
    )

    # Replan cap is advice, not a brake: the turn finishes with its gaps.
    assert result.accepted is True
    assert result.evidence_status.value in {"partial", "unverified"}
    assert any(
        event.kind is EventKind.CONTROL_DECISION
        and event.payload.get("decision") == "replan_cap_reached"
        and event.payload.get("continued") is True
        for event in ledger.read()
    )


def test_failed_step_can_be_repaired_and_closes_debt() -> None:
    ledger = Ledger.in_memory("task-1")
    plan = PlanProposal(
        steps=(
            StepContract(
                id=1,
                kind=StepKind.VERIFY,
                intent=ToolIntent(capability=Capability.VERIFY),
                expects=(
                    Obligation(
                        id="test-retry",
                        kind=PropositionKind.TEST_PASSED,
                        target="tests/test_calc.py",
                        source=ObligationSource.PLAN,
                    ),
                ),
            ),
        )
    )
    runtime = LoopRuntime(
        catalog=FakeCatalog(),
        gateway=FlakyGateway(),
        controller=VerificationController(),
        ledger=ledger,
    )

    result = runtime.run(_calc_spec(), _follow(plan))

    assert result.accepted is True
    assert not result.debt
    assert any(event.kind is EventKind.DEBT_CLOSED for event in ledger.read())


def _two_step_plan() -> PlanProposal:
    return PlanProposal(
        steps=(
            StepContract(
                id=1,
                kind=StepKind.INSPECT,
                intent=ToolIntent(capability=Capability.READ),
            ),
            StepContract(
                id=2,
                kind=StepKind.EDIT,
                intent=ToolIntent(capability=Capability.EDIT),
                depends_on=(1,),
            ),
        )
    )


def test_plan_react_records_per_step_work_and_closes_in_order() -> None:
    ledger = Ledger.in_memory("task-1")
    seen: list[int] = []

    def actor(view, step, calls):
        seen.append(step.id)
        return CallTool(step.intent or ToolIntent(capability=Capability.READ))

    result = _runtime(ledger).run(
        _calc_spec(), _react(_two_step_plan(), actor)
    )

    assert result.accepted is True
    assert seen == [1, 2], "每次只推进一个激活步骤"
    started = [
        event.payload["step_id"]
        for event in ledger.read(EventKind.STEP_STARTED)
    ]
    assert started == [1, 2]
    assert [event.kind for event in ledger.read(EventKind.STEP_CLOSED)] == [
        EventKind.STEP_CLOSED,
        EventKind.STEP_CLOSED,
    ]
    receipts = ledger.read(EventKind.TOOL_RECEIPT)
    assert len(receipts) == 2, "每一步都留下回执"


def test_plan_react_step_budget_is_visible_in_the_ledger() -> None:
    ledger = Ledger.in_memory("task-1")

    result = _runtime(ledger).run(
        _calc_spec(),
        _react(
            lambda view: PlanProposal(
                steps=(
                    StepContract(
                        id=1,
                        kind=StepKind.INSPECT,
                        intent=ToolIntent(capability=Capability.READ),
                        expects=(
                            Obligation(
                                id="impossible",
                                kind=PropositionKind.FILE_CHANGED,
                                target="never.py",
                                source=ObligationSource.PLAN,
                            ),
                        ),
                    ),
                )
            ),
            lambda view, step, calls: CallTool(
                ToolIntent(capability=Capability.READ)
            ),
            step_calls=2,
        ),
    )

    explored = ledger.read(EventKind.STEP_EXPLORED)
    assert explored, "步内探索必须有账本记录"
    assert explored[0].payload["decision"] == "budget_exhausted"
    assert explored[0].payload["calls"] == 2
    # Budget exhaustion is a label: the turn ends with its gaps recorded.
    assert result.accepted is True, "预算耗尽是标签，不是运行失败"
    assert result.evidence_status.value == "partial"
    assert result.debt


def test_plan_react_never_closes_a_step_without_its_expectation() -> None:
    ledger = Ledger.in_memory("task-1")

    result = _runtime(ledger).run(
        _calc_spec(),
        _react(
            lambda view: PlanProposal(
                steps=(
                    StepContract(
                        id=1,
                        kind=StepKind.EDIT,
                        intent=ToolIntent(capability=Capability.READ),
                        expects=(
                            Obligation(
                                id="needs-edit",
                                kind=PropositionKind.FILE_CHANGED,
                                target="calc/add.py",
                                source=ObligationSource.PLAN,
                            ),
                        ),
                    ),
                )
            ),
            lambda view, step, calls: Finish("step looks done"),
        ),
    )

    assert result.accepted is True
    assert result.debt




def test_same_file_edit_steps_each_apply_their_own_write() -> None:
    """#462: several edit steps on one file share ``file_changed <file>``.

    The first step's write pre-satisfied the later steps' expectation, so the
    auto-close marked them "satisfied" after their first *read* and they never
    applied their own distinct edits (six same-file edit steps closed with only
    two ``apply_patch`` calls).  Each step must write its own concrete content.
    """

    ledger = Ledger.in_memory("task-1")
    plan = PlanProposal(
        steps=(
            StepContract(
                id=1,
                kind=StepKind.EDIT,
                intent=ToolIntent(
                    capability=Capability.EDIT,
                    params={"files": [{"path": "calc/add.py", "content": "a"}]},
                ),
                targets=("calc/add.py",),
                expects=(
                    Obligation(
                        id="e1",
                        kind=PropositionKind.FILE_CHANGED,
                        target="calc/add.py",
                        source=ObligationSource.PLAN,
                    ),
                ),
            ),
            StepContract(
                id=2,
                kind=StepKind.EDIT,
                intent=ToolIntent(
                    capability=Capability.EDIT,
                    params={"files": [{"path": "calc/add.py", "content": "b"}]},
                ),
                targets=("calc/add.py",),
                expects=(
                    Obligation(
                        id="e2",
                        kind=PropositionKind.FILE_CHANGED,
                        target="calc/add.py",
                        source=ObligationSource.PLAN,
                    ),
                ),
            ),
        )
    )

    def actor(view, step, calls):
        # Each step reads the file first, then applies its own edit.
        if calls == 1:
            return CallTool(ToolIntent(capability=Capability.READ))
        return CallTool(step.intent)

    result = _runtime(ledger).run(_calc_spec(), _react(plan, actor))

    mutate_receipts = [
        event.payload["receipt"]["tool"]
        for event in ledger.read(EventKind.TOOL_RECEIPT)
        if event.payload["receipt"]["tool"] == "mutate"
    ]
    assert result.accepted is True
    assert len(mutate_receipts) == 2, "each edit step must apply its own write"


def test_step_verification_reaches_the_step_reviewer() -> None:
    """Reflection reads the deterministic verdicts; it never produces them."""

    ledger = Ledger.in_memory("task-1")
    seen: list[tuple[str, str]] = []
    plan = PlanProposal(
        steps=(
            StepContract(
                id=1,
                kind=StepKind.VERIFY,
                intent=ToolIntent(capability=Capability.VERIFY),
                expects=(
                    Obligation(
                        id="needs-tests",
                        kind=PropositionKind.TEST_PASSED,
                        target="tests/test_calc.py",
                        source=ObligationSource.PLAN,
                    ),
                ),
            ),
        )
    )

    def reviewer(view, step, action):
        for verdict in view.step_verdicts:
            seen.append((verdict.obligation_id, verdict.status.value))
        return None

    _runtime(ledger).run(
        _calc_spec(),
        _react(
            plan,
            lambda view, step, calls: (
                CallTool(ToolIntent(capability=Capability.READ))
                if calls == 1
                else Finish("step done")
            ),
            step_reviewer=reviewer,
        ),
    )

    assert seen, "步骤级校验必须喂给反思"
    assert ("needs-tests", "violated") in seen


def test_reflect_fires_after_each_deterministic_step_close() -> None:
    """plan → react → deterministic verify → reflect, before the next step.

    The happy path closes a step by *verification*, not by the actor saying
    "finish", so the before-release review never runs there.  The reviewer must
    still be consulted once per closed step, seeing that step's deterministic
    verdicts, before the next step's react begins.
    """

    ledger = Ledger.in_memory("task-1")
    plan = PlanProposal(
        steps=(
            StepContract(
                id=1,
                kind=StepKind.EDIT,
                intent=ToolIntent(capability=Capability.EDIT),
                expects=(
                    Obligation(
                        id="edit-1",
                        kind=PropositionKind.FILE_CHANGED,
                        target="calc/add.py",
                        source=ObligationSource.PLAN,
                    ),
                ),
            ),
            StepContract(
                id=2,
                kind=StepKind.VERIFY,
                intent=ToolIntent(capability=Capability.VERIFY),
                depends_on=(1,),
                expects=(
                    Obligation(
                        id="test-1",
                        kind=PropositionKind.TEST_PASSED,
                        target="tests/test_calc.py",
                        source=ObligationSource.PLAN,
                    ),
                ),
            ),
        )
    )
    reviewed: list[tuple[int, list[str]]] = []

    def reviewer(view, step, action):
        reviewed.append(
            (step.id, [verdict.status.value for verdict in view.step_verdicts])
        )
        return None

    result = _runtime(ledger).run(
        _calc_spec(),
        _react(
            plan,
            lambda view, step, calls: CallTool(step.intent),
            step_reviewer=reviewer,
        ),
    )

    assert result.accepted is True
    # Step 1 closes satisfied → the reviewer reflects on it with its satisfied
    # verdict, then step 2 runs.  Step 2 is the last step: no step follows it,
    # so the loop does not re-enter the step sub-loop and no review fires for it.
    assert reviewed == [(1, ["satisfied"])]


def test_every_closed_step_records_one_step_verified_event() -> None:
    ledger = Ledger.in_memory("task-1")

    _runtime(ledger).run(
        _calc_spec(),
        _react(
            _two_step_plan(),
            lambda view, step, calls: CallTool(
                step.intent or ToolIntent(capability=Capability.READ)
            ),
        ),
    )

    verified = ledger.read(EventKind.STEP_VERIFIED)
    assert [event.payload["step_id"] for event in verified] == [1, 2]
    assert all(event.payload["status"] == "satisfied" for event in verified)
    # individual verdicts are still there: the summary does not replace them
    assert ledger.read(EventKind.STEP_VERDICT)


def test_plan_review_added_step_actually_runs() -> None:
    ledger = Ledger.in_memory("task-1")
    reviewed = PlanProposal(
        steps=_two_step_plan().steps
        + (
            StepContract(
                id=3,
                kind=StepKind.VERIFY,
                intent=ToolIntent(capability=Capability.VERIFY),
            ),
        )
    )

    result = _runtime(ledger).run(
        _calc_spec(),
        _react(
            lambda view: _two_step_plan(),
            lambda view, step, calls: CallTool(
                step.intent or ToolIntent(capability=Capability.READ)
            ),
            plan_reviewer=lambda view, plan: reviewed,
        ),
    )

    assert result.accepted is True
    started = [event.payload["step_id"] for event in ledger.read(EventKind.STEP_STARTED)]
    assert started == [1, 2, 3], "计划审查补进来的步骤必须真的执行"
    assert len(ledger.read(EventKind.TOOL_RECEIPT)) == 3


def test_plan_review_decision_is_recorded_as_plan_reviewed() -> None:
    ledger = Ledger.in_memory("task-1")

    _runtime(ledger).run(
        _calc_spec(),
        _react(
            lambda view: _two_step_plan(),
            lambda view, step, calls: CallTool(
                step.intent or ToolIntent(capability=Capability.READ)
            ),
            plan_reviewer=lambda view, plan: None,
        ),
    )

    reviewed = ledger.read(EventKind.PLAN_REVIEWED)
    assert len(reviewed) == 1
    assert reviewed[0].payload["decision"] == "accepted"
    assert reviewed[0].payload["added_steps"] == 0
    assert not ledger.read(EventKind.REFLECTION_PROPOSED)


def test_step_review_corrects_a_failing_step_before_release() -> None:
    ledger = Ledger.in_memory("task-1")
    # The step must run pytest.  Its first action is a read, so the step stays
    # open (violated) — that is exactly when a review can still fix it.
    plan = PlanProposal(
        steps=(
            StepContract(
                id=1,
                kind=StepKind.VERIFY,
                intent=ToolIntent(capability=Capability.VERIFY),
                expects=(
                    Obligation(
                        id="needs-tests",
                        kind=PropositionKind.TEST_PASSED,
                        target="tests/test_calc.py",
                        source=ObligationSource.PLAN,
                    ),
                ),
            ),
        )
    )

    result = _runtime(ledger).run(
        _calc_spec(),
        _react(
            lambda view: plan,
            lambda view, step, calls: (
                CallTool(ToolIntent(capability=Capability.READ))
                if calls == 1
                else Finish("step done")
            ),
            step_reviewer=lambda view, step, action: CallTool(
                ToolIntent(capability=Capability.VERIFY)
            ),
        ),
    )

    assert result.accepted is True
    receipts = [
        event.payload["receipt"]["tool"] for event in ledger.read(EventKind.TOOL_RECEIPT)
    ]
    assert receipts == ["inspect", "check"], "审查在同一步骤内补上真正的验证"
    started = [
        event.payload["step_id"] for event in ledger.read(EventKind.STEP_STARTED)
    ]
    assert started == [1], "修正发生在同一步骤，没有越步"
    assert not result.debt


def test_step_review_cannot_bypass_an_unmet_expectation() -> None:
    ledger = Ledger.in_memory("task-1")
    plan = PlanProposal(
        steps=(
            StepContract(
                id=1,
                kind=StepKind.EDIT,
                intent=ToolIntent(capability=Capability.READ),
                expects=(
                    Obligation(
                        id="needs-edit",
                        kind=PropositionKind.FILE_CHANGED,
                        target="calc/add.py",
                        source=ObligationSource.PLAN,
                    ),
                ),
            ),
        )
    )

    result = _runtime(ledger).run(
        _calc_spec(),
        _react(
            lambda view: plan,
            lambda view, step, calls: Finish("looks done"),
            step_reviewer=lambda view, step, action: None,
        ),
    )

    assert result.accepted is True
    assert result.debt




def test_invalid_plan_is_rejected_without_crashing() -> None:
    ledger = Ledger.in_memory("task-1")
    bad = PlanProposal(
        steps=(
            StepContract(
                id=1,
                kind=StepKind.EDIT,
                intent=ToolIntent(capability=Capability.EDIT),
                depends_on=(1,),
            ),
        )
    )
    result = _runtime(ledger).run(
        _calc_spec(), ScriptedStrategy([SubmitPlan(bad), Finish("done")])
    )

    assert result.accepted is True
    assert any(
        event.kind is EventKind.BINDING_FAILED
        and event.payload.get("status") == "invalid_plan"
        for event in ledger.read()
    )


def test_finalizer_does_not_commit_for_a_false_claim() -> None:
    ledger = Ledger.in_memory("task-1")
    finalizer = FakeFinalizer()
    runtime = _runtime(ledger, finalizer=finalizer)
    false_claim = Claim(
        id="false",
        kind=PropositionKind.FILE_CHANGED,
        target="missing.py",
        source=ClaimSource.LLM,
    )

    result = runtime.run(
        _calc_spec(),
        ScriptedStrategy(
            [
                CallTool(ToolIntent(capability=Capability.EDIT)),
                Finish("fixed", claims=(false_claim,)),
            ]
        ),
    )

    assert result.accepted is True
    assert result.evidence_status.value == "contradicted"
    assert finalizer.calls == 0
    assert result.finalize_sha is None


def test_finalizer_satisfies_a_commit_step_without_a_model_commit() -> None:
    ledger = Ledger.in_memory("task-1")
    runtime = _runtime(ledger, finalizer=FakeFinalizer())
    result = runtime.run(
        _calc_spec(),
        ScriptedStrategy(
            [
                SubmitPlan(_plan()),
                CallTool(ToolIntent(capability=Capability.EDIT)),
                CallTool(ToolIntent(capability=Capability.VERIFY)),
                Finish(
                    "done",
                    claims=(
                        Claim(
                            id="commit-finalizer",
                            kind=PropositionKind.COMMIT_CREATED,
                            source=ClaimSource.LLM,
                        ),
                    ),
                ),
            ]
        ),
    )

    assert result.accepted is True
    assert result.finalize_sha == "def5678"
    assert len(ledger.read(EventKind.STEP_CLOSED)) == 3

    events = ledger.read()
    preflight = next(
        index
        for index, event in enumerate(events)
        if event.kind is EventKind.AUDIT_REPORTED
        and event.payload.get("scope") == "preflight"
    )
    intent = next(
        index
        for index, event in enumerate(events)
        if event.kind is EventKind.DELIVERY_ATTEMPTED
        and event.payload.get("status") == "intent"
    )
    receipt = next(
        index
        for index, event in enumerate(events)
        if event.kind is EventKind.TOOL_RECEIPT
        and event.payload.get("receipt", {}).get("tool") == "finalizer"
    )
    assert preflight < intent < receipt


class BadFinalizer(FakeFinalizer):
    def __init__(self) -> None:
        super().__init__()
        self.rolled_back: list[str] = []

    def finalize(self, **kwargs):
        self.calls += 1
        del kwargs
        return type(
            "Outcome",
            (),
            {
                "accepted": True,
                "created": True,
                "commit_sha": "def5678",
                "files": ("outside.py",),
                "reason": "",
            },
        )()

    def rollback(self, commit_sha: str) -> tuple[bool, str]:
        self.rolled_back.append(commit_sha)
        return True, ""


def test_plan_only_mode_stops_after_accepted_plan() -> None:
    ledger = Ledger.in_memory("task-1")
    gateway = CountingGateway()
    runtime = LoopRuntime(
        catalog=FakeCatalog(),
        gateway=gateway,
        controller=VerificationController(),
        ledger=ledger,
    )

    result = runtime.run(
        replace(_calc_spec(), mode=TaskMode.PLAN),
        ScriptedStrategy(
            [
                SubmitPlan(_plan()),
                CallTool(ToolIntent(capability=Capability.EDIT)),
            ]
        ),
    )

    assert result.phase is TaskPhase.PLANNED
    # plan-only is a deliberate stop: no execution was requested.
    assert result.accepted is False
    assert "edit, verify, record" in result.answer
    assert "1. edit · calc/add.py" in result.answer
    assert result.debt == ()
    assert gateway.calls == 0
    assert ledger.read(EventKind.TOOL_RECEIPT) == ()
    assert ledger.read(EventKind.STEP_STARTED) == ()
    assert len(ledger.read(EventKind.PLAN_ACCEPTED)) == 1


def test_plan_only_renders_a_plan_without_analysis() -> None:
    ledger = Ledger.in_memory("task-1")
    runtime = LoopRuntime(
        catalog=FakeCatalog(),
        gateway=CountingGateway(),
        controller=VerificationController(),
        ledger=ledger,
    )
    plan = PlanProposal(
        steps=(StepContract(id=7, kind=StepKind.THINK),)
    )

    result = runtime.run(
        replace(_calc_spec(), mode=TaskMode.PLAN),
        ScriptedStrategy([SubmitPlan(plan)]),
    )

    assert result.phase is TaskPhase.PLANNED
    assert result.answer == "7. think"


def _edit_step(path: str, content: str) -> StepContract:
    return StepContract(
        id=1,
        kind=StepKind.EDIT,
        intent=ToolIntent(
            capability=Capability.EDIT,
            params={"files": [{"path": path, "content": content}]},
        ),
        targets=(path,),
    )


def test_plan_only_demotes_a_write_over_an_existing_file(
    tmp_path: Path,
) -> None:
    """A plan-only turn cannot read, so it cannot author an existing file.

    Measured C10 approval run: the plan carried
    ``"<minimal fix of the buggy function body ...>"`` as the content of the
    real ``buggy_calc.py``; approval wrote it over the source.  The step stays
    (it is still planned work) but its payload does not — execution reads the
    file and materializes the change.
    """

    (tmp_path / "calc.py").write_text(
        "def f():\n    raise ValueError\n", encoding="utf-8"
    )
    ledger = Ledger.in_memory("task-1")
    gateway = CountingGateway()
    runtime = LoopRuntime(
        catalog=FakeCatalog(),
        gateway=gateway,
        controller=VerificationController(),
        ledger=ledger,
    )

    result = runtime.run(
        replace(
            _calc_spec(), mode=TaskMode.PLAN, workspace=str(tmp_path)
        ),
        ScriptedStrategy(
            [
                SubmitPlan(
                    PlanProposal(steps=(_edit_step("calc.py", "<minimal fix>"),))
                )
            ]
        ),
    )

    assert result.phase is TaskPhase.PLANNED
    assert gateway.calls == 0
    accepted = ledger.read(EventKind.PLAN_ACCEPTED)[-1]
    params = accepted.payload["plan"]["steps"][0]["intent"]["params"]
    assert "files" not in params


def test_plan_only_keeps_a_write_that_creates_a_new_file(
    tmp_path: Path,
) -> None:
    ledger = Ledger.in_memory("task-1")
    runtime = LoopRuntime(
        catalog=FakeCatalog(),
        gateway=CountingGateway(),
        controller=VerificationController(),
        ledger=ledger,
    )

    runtime.run(
        replace(
            _calc_spec(), mode=TaskMode.PLAN, workspace=str(tmp_path)
        ),
        ScriptedStrategy(
            [
                SubmitPlan(
                    PlanProposal(
                        steps=(_edit_step("new.py", "x = 1\n"),)
                    )
                )
            ]
        ),
    )

    accepted = ledger.read(EventKind.PLAN_ACCEPTED)[-1]
    params = accepted.payload["plan"]["steps"][0]["intent"]["params"]
    assert params["files"][0]["content"] == "x = 1\n"


def _ledger_plan_digest(ledger: Ledger) -> str:
    accepted = ledger.read(EventKind.PLAN_ACCEPTED)[-1]
    return hashlib.sha256(
        canonical_json(accepted.payload["plan"]).encode("utf-8")
    ).hexdigest()


def test_resume_planned_executes_approved_plan_in_same_ledger() -> None:
    ledger = Ledger.in_memory("task-1")
    plan = PlanProposal(
        analysis="edit then verify",
        steps=_plan().steps[:2],
    )
    planned = _runtime(ledger).run(
        replace(_calc_spec(), mode=TaskMode.PLAN),
        ScriptedStrategy([SubmitPlan(plan)]),
    )
    assert planned.phase is TaskPhase.PLANNED

    result = _runtime(ledger).resume_planned(
        _calc_spec(),
        ScriptedStrategy(
            [
                CallTool(ToolIntent(capability=Capability.EDIT)),
                CallTool(ToolIntent(capability=Capability.VERIFY)),
                Finish("done"),
            ]
        ),
        plan,
        plan_digest=_ledger_plan_digest(ledger),
        approval_id="approval-1",
    )

    events = ledger.read()
    assert result.phase is TaskPhase.FINALIZED
    assert result.accepted is True
    assert len(ledger.read(EventKind.TASK_STARTED)) == 1
    assert len(ledger.read(EventKind.PLAN_ACCEPTED)) == 1
    approved = ledger.read(EventKind.PLAN_APPROVED)
    assert len(approved) == 1
    assert approved[0].payload["approval_id"] == "approval-1"
    assert approved[0].payload["approved"] is True
    assert len(ledger.read(EventKind.STEP_STARTED)) == 2
    assert events[-1].kind is not EventKind.TASK_STARTED


def test_resume_planned_rejects_wrong_digest_and_missing_approval() -> None:
    ledger = Ledger.in_memory("task-1")
    plan = PlanProposal(analysis="edit then verify", steps=_plan().steps[:2])
    _runtime(ledger).run(
        replace(_calc_spec(), mode=TaskMode.PLAN),
        ScriptedStrategy([SubmitPlan(plan)]),
    )

    with pytest.raises(ValueError, match="approval_id"):
        _runtime(ledger).resume_planned(
            _calc_spec(),
            ScriptedStrategy([]),
            plan,
            plan_digest=_ledger_plan_digest(ledger),
            approval_id="",
        )
    with pytest.raises(ValueError, match="plan_digest"):
        _runtime(ledger).resume_planned(
            _calc_spec(),
            ScriptedStrategy([]),
            plan,
            plan_digest="",
            approval_id="approval-1",
        )
    with pytest.raises(ValueError, match="digest"):
        _runtime(ledger).resume_planned(
            _calc_spec(),
            ScriptedStrategy([]),
            plan,
            plan_digest="not-the-plan",
            approval_id="approval-1",
        )

    # The right digest must not authorize a different executable plan.
    digest = _ledger_plan_digest(ledger)
    before = ledger.read()
    with pytest.raises(ValueError, match="digest"):
        _runtime(ledger).resume_planned(
            _calc_spec(), ScriptedStrategy([]), replace(plan, steps=plan.steps[:1]),
            plan_digest=digest, approval_id="approval-1",
        )
    assert ledger.read() == before

    ledger.append(EventKind.PLAN_REJECTED, EventSource.USER,
                  {"approved": False, "plan_digest": digest})
    before = ledger.read()
    with pytest.raises(ValueError, match="rejected"):
        _runtime(ledger).resume_planned(
            _calc_spec(), ScriptedStrategy([]), plan,
            plan_digest=digest, approval_id="approval-2",
        )
    assert ledger.read() == before
    ledger.append(EventKind.TASK_STARTED, EventSource.RUNTIME, {"objective": "again"})
    with pytest.raises(ValueError, match="no accepted plan"):
        _runtime(ledger).resume_planned(
            _calc_spec(), ScriptedStrategy([]), plan,
            plan_digest=digest, approval_id="approval-2",
        )
    assert not ledger.read(EventKind.PLAN_APPROVED)


def test_resume_planned_rejects_plan_mode_and_missing_accepted_plan() -> None:
    fresh = Ledger.in_memory("task-1")
    plan = PlanProposal(analysis="edit", steps=_plan().steps[:1])
    with pytest.raises(ValueError, match="execution TaskMode"):
        _runtime(fresh).resume_planned(
            replace(_calc_spec(), mode=TaskMode.PLAN),
            ScriptedStrategy([]),
            plan,
            plan_digest="x",
            approval_id="approval-1",
        )
    with pytest.raises(ValueError, match="no accepted plan"):
        _runtime(fresh).resume_planned(
            _calc_spec(),
            ScriptedStrategy([]),
            plan,
            plan_digest="x",
            approval_id="approval-1",
        )


def test_plan_only_invalid_plan_is_blocked_not_planned() -> None:
    ledger = Ledger.in_memory("task-1")
    invalid = PlanProposal(
        analysis="duplicate step id",
        steps=(_plan().steps[0], _plan().steps[0]),
    )
    result = _runtime(ledger).run(
        replace(_calc_spec(), mode=TaskMode.PLAN),
        ScriptedStrategy([SubmitPlan(invalid)]),
    )

    assert result.phase is TaskPhase.BLOCKED
    assert "计划生成失败" in result.answer
    assert ledger.read(EventKind.PLAN_ACCEPTED) == ()


def test_plan_only_empty_plan_is_blocked_not_planned() -> None:
    ledger = Ledger.in_memory("task-1")
    empty = PlanProposal(analysis="empty", steps=())
    result = _runtime(ledger).run(
        replace(_calc_spec(), mode=TaskMode.PLAN),
        ScriptedStrategy([SubmitPlan(empty)]),
    )

    assert result.phase is TaskPhase.BLOCKED
    assert result.accepted is False
    assert result.answer
    assert ledger.read(EventKind.PLAN_ACCEPTED) == ()
    assert ledger.read(EventKind.STEP_STARTED) == ()


def test_resume_planned_rejects_existing_execution_events() -> None:
    second = Ledger.in_memory("task-2")
    plan = PlanProposal(analysis="edit", steps=_plan().steps[:1])
    _runtime(second).run(
        replace(_calc_spec(), task_id="task-2", mode=TaskMode.PLAN),
        ScriptedStrategy([SubmitPlan(plan)]),
    )
    second.append(
        EventKind.STEP_STARTED,
        EventSource.RUNTIME,
        {"step_id": 1, "task": "task-1", "kind": "edit"},
        step_id="1",
    )
    with pytest.raises(ValueError, match="execution events"):
        _runtime(second).resume_planned(
            replace(_calc_spec(), task_id="task-2"),
            ScriptedStrategy([]),
            plan,
            plan_digest=_ledger_plan_digest(second),
            approval_id="approval-1",
        )


def test_resume_planned_rejects_a_second_resume() -> None:
    ledger = Ledger.in_memory("task-1")
    plan = PlanProposal(analysis="edit then verify", steps=_plan().steps[:2])
    _runtime(ledger).run(
        replace(_calc_spec(), mode=TaskMode.PLAN),
        ScriptedStrategy([SubmitPlan(plan)]),
    )
    runtime = _runtime(ledger)
    runtime.resume_planned(
        _calc_spec(),
        ScriptedStrategy(
            [
                CallTool(ToolIntent(capability=Capability.EDIT)),
                CallTool(ToolIntent(capability=Capability.VERIFY)),
                Finish("done"),
            ]
        ),
        plan,
        plan_digest=_ledger_plan_digest(ledger),
        approval_id="approval-1",
    )

    with pytest.raises(ValueError, match="planned phase"):
        runtime.resume_planned(
            _calc_spec(),
            ScriptedStrategy([]),
            plan,
            plan_digest=_ledger_plan_digest(ledger),
            approval_id="approval-2",
        )


def test_plan_only_mode_refuses_non_plan_actions() -> None:
    ledger = Ledger.in_memory("task-1")
    gateway = CountingGateway()
    runtime = LoopRuntime(
        catalog=FakeCatalog(),
        gateway=gateway,
        controller=VerificationController(),
        ledger=ledger,
    )

    result = runtime.run(
        replace(_calc_spec(), mode=TaskMode.PLAN),
        ScriptedStrategy(
            [CallTool(ToolIntent(capability=Capability.EDIT))]
        ),
    )

    assert result.phase is TaskPhase.BLOCKED
    assert result.accepted is False
    assert gateway.calls == 0
    assert ledger.read(EventKind.TOOL_RECEIPT) == ()


def test_blocked_delivery_rolls_back_the_finalizer_commit() -> None:
    ledger = Ledger.in_memory("task-1")
    finalizer = BadFinalizer()
    runtime = _runtime(ledger, finalizer=finalizer)

    result = runtime.run(
        _calc_spec(),
        ScriptedStrategy(
            [
                SubmitPlan(_plan()),
                CallTool(ToolIntent(capability=Capability.EDIT)),
                CallTool(ToolIntent(capability=Capability.VERIFY)),
                Finish("done"),
            ]
        ),
    )

    # The bad commit is rolled back; the turn itself still completes.
    assert result.accepted is True
    assert finalizer.rolled_back == ["def5678"]
    from xenon.ledger.projections import project_task_state

    state = project_task_state(ledger.read())
    assert all(item.get("sha") != "def5678" for item in state["commits"])
    assert any(
        event.kind is EventKind.DELIVERY_ATTEMPTED
        and event.payload.get("status") == "rolled_back"
        for event in ledger.read()
    )
    assert any(
        event.kind is EventKind.AUDIT_REPORTED
        and event.payload.get("scope") == "preflight"
        for event in ledger.read()
    )


def test_dag_ready_step_is_selected_before_plan_order() -> None:
    ledger = Ledger.in_memory("task-1")
    step1 = StepContract(
        id=1,
        kind=StepKind.EDIT,
        intent=ToolIntent(capability=Capability.EDIT),
        expects=(
            Obligation(
                id="dag-edit",
                kind=PropositionKind.FILE_CHANGED,
                target="calc/add.py",
                source=ObligationSource.PLAN,
            ),
        ),
    )
    step2 = StepContract(
        id=2,
        kind=StepKind.VERIFY,
        intent=ToolIntent(capability=Capability.VERIFY),
        depends_on=(1,),
        expects=(
            Obligation(
                id="dag-test",
                kind=PropositionKind.TEST_PASSED,
                target="tests/test_calc.py",
                source=ObligationSource.PLAN,
            ),
        ),
    )
    plan = PlanProposal(steps=(step2, step1))

    result = _runtime(ledger).run(_calc_spec(), _follow(plan))

    assert result.accepted is True
    started = [
        event.payload["step_id"]
        for event in ledger.read(EventKind.STEP_STARTED)
    ]
    assert started == [1, 2]


def test_an_expectation_the_step_cannot_prove_is_dropped_at_acceptance() -> None:
    """A shell/read step can never bind ``test_passed``; do not chase it.

    Measured run: a ``shell`` listing step was bound to ``test_passed``.  V1
    said "no passing test fact" forever, the repair loop re-proposed a refused
    command, and the refusal cap blocked the turn.  The impossible obligation
    is dropped when the plan is accepted — with a note — so the step can close.
    """

    ledger = Ledger.in_memory("task-1")
    step = StepContract(
        id=1,
        kind=StepKind.INSPECT,
        intent=ToolIntent(capability=Capability.READ, params={"file_path": "calc/add.py"}),
        targets=("calc/add.py",),
        expects=(
            Obligation(
                id="e1",
                kind=PropositionKind.TEST_PASSED,
                target="tests/test_calc.py",
                source=ObligationSource.PLAN,
            ),
            Obligation(
                id="e2",
                kind=PropositionKind.FILE_CHANGED,
                target="calc/add.py",
                source=ObligationSource.PLAN,
            ),
        ),
    )

    result = _runtime(ledger).run(
        _calc_spec(), _follow(PlanProposal(steps=(step,)))
    )

    dropped = [
        event.payload
        for event in ledger.read(EventKind.CONTROL_DECISION)
        if event.payload.get("decision") == "drop_unprovable_expects"
    ]
    assert dropped, "dropping an impossible expectation must be recorded"
    assert "test_passed" in dropped[0]["dropped"][0]
    # The provable expectation is untouched and the turn is not blocked.
    started = ledger.read(EventKind.STEP_STARTED)
    assert [item["id"] for item in started[0].payload["expects"]] == ["e2"]
    assert result.phase is not TaskPhase.BLOCKED


def test_a_verify_step_keeps_its_test_passed_expectation() -> None:
    """The rule is structural: verify steps *can* bind a test fact."""

    from xenon.kernel.runtime import _drop_unprovable_expects

    step = StepContract(
        id=1,
        kind=StepKind.VERIFY,
        intent=ToolIntent(capability=Capability.VERIFY),
        expects=(
            Obligation(
                id="e1",
                kind=PropositionKind.TEST_PASSED,
                target="tests/test_calc.py",
                source=ObligationSource.PLAN,
            ),
        ),
    )

    kept, dropped = _drop_unprovable_expects((step,))

    assert dropped == ()
    assert kept[0].expects == step.expects

    # The planner confused running the protected test with creating it.
    target = "tests/test_calc.py"
    invented = Obligation("create", PropositionKind.FILE_CREATED, target, source=ObligationSource.PLAN)
    protected = WriteScope(protected_paths=(target,))
    verify = replace(
        step, intent=ToolIntent(Capability.VERIFY, {"test_paths": [target]}),
        expects=(*step.expects, invented),
    )
    kept, dropped = _drop_unprovable_expects((verify,), protected)
    assert kept[0].expects == step.expects and len(dropped) == 1
    assert _drop_unprovable_expects((verify,))[0] == (verify,)
    user = replace(verify, expects=(replace(invented, source=ObligationSource.USER),))
    assert _drop_unprovable_expects((user,), protected)[0] == (user,)


def test_planned_tests_without_expects_cannot_be_satisfied_by_a_read() -> None:
    step = StepContract(
        id=1, kind=StepKind.VERIFY,
        intent=ToolIntent(Capability.VERIFY, {"test_paths": ["tests/test_calc.py"]}),
    )
    ledger = Ledger.in_memory("task-1")
    result = _runtime(ledger).run(
        _calc_spec(),
        _react(PlanProposal((step,)), lambda *_: CallTool(
            ToolIntent(Capability.READ, {"file_path": "calc/add.py"})
        ), step_calls=1),
    )
    assert any(d.obligation.kind is PropositionKind.TEST_PASSED for d in result.debt)
    assert result.evidence_status.value != "verified"


def test_planned_test_paths_remain_separate_including_parameter_commas():
    from xenon.kernel.runtime import _require_planned_effects

    paths = ["test_a.py", "other suite/test_b.py::test_pair[a,b]", "test_a.py"]
    existing = Obligation(
        "explicit", PropositionKind.TEST_PASSED, paths[0],
        expect={"min_passed": 2}, source=ObligationSource.PLAN,
    )
    step = StepContract(
        id=4, kind=StepKind.VERIFY,
        intent=ToolIntent(Capability.VERIFY, {"test_paths": paths}),
        expects=(existing,),
    )
    updated = _require_planned_effects(step, 7)
    assert [o.target for o in updated.expects] == [
        "test_a.py", "other suite/test_b.py::test_pair[a,b]",
    ]
    assert updated.expects[0] == existing
    assert _require_planned_effects(updated, 7) == updated


def test_cyclic_plan_is_rejected() -> None:
    ledger = Ledger.in_memory("task-1")
    first = StepContract(
        id=1,
        kind=StepKind.EDIT,
        intent=ToolIntent(capability=Capability.EDIT),
        depends_on=(2,),
    )
    second = StepContract(
        id=2,
        kind=StepKind.VERIFY,
        intent=ToolIntent(capability=Capability.VERIFY),
        depends_on=(1,),
    )
    result = _runtime(ledger).run(
        _calc_spec(),
        ScriptedStrategy(
            [SubmitPlan(PlanProposal(steps=(first, second))), Finish("done")]
        ),
    )

    assert result.accepted is True
    assert any(
        event.kind is EventKind.BINDING_FAILED
        and event.payload.get("status") == "invalid_plan"
        and "cycle" in str(event.payload.get("reason"))
        for event in ledger.read()
    )


def test_plan_first_closes_each_step_and_advances() -> None:
    ledger = Ledger.in_memory("task-1")
    runtime = _runtime(ledger)
    result = runtime.run(_calc_spec(), _follow(_plan()))

    assert result.accepted is True
    assert result.evidence_status.value == "verified"
    closed = ledger.read(EventKind.STEP_CLOSED)
    assert [event.payload["step_id"] for event in closed] == [1, 2, 3]
    started = ledger.read(EventKind.STEP_STARTED)
    assert [event.payload["step_id"] for event in started] == [1, 2, 3]
    plan = ledger.project("plan")
    assert plan["steps"]["1"]["status"] == "closed"
    assert plan["steps"]["3"]["status"] == "closed"


def test_finishing_before_a_plan_step_blocks_delivery() -> None:
    ledger = Ledger.in_memory("task-1")
    runtime = _runtime(ledger)
    script = ScriptedStrategy(
        [
            SubmitPlan(_plan()),
            CallTool(ToolIntent(capability=Capability.EDIT)),
            Finish("done too early"),
        ]
    )

    result = runtime.run(_calc_spec(), script)

    assert result.accepted is True
    assert result.evidence_status.value == "partial"
    assert any(item.obligation.id == "test-1" for item in result.debt)
    assert any(
        event.kind is EventKind.DEBT_OPENED
        and event.payload["obligation_id"] == "test-1"
        for event in ledger.read()
    )


def test_finish_without_any_evidence_does_not_deliver() -> None:
    ledger = Ledger.in_memory("task-1")
    result = _runtime(ledger).run(
        _calc_spec(), ScriptedStrategy([Finish("all done")])
    )

    # A run with no evidence finishes with an UNVERIFIED label, not a block.
    assert result.accepted is True
    assert result.phase.value == "finalized"
    assert result.debt
    assert result.answer == "all done"
    assert result.evidence_status.value == "unverified"


def test_prior_commit_is_not_reused_for_a_later_task() -> None:
    ledger = Ledger.in_memory("task-1")
    first = _runtime(ledger).run(
        _calc_spec(),
        ScriptedStrategy(
            [
                CallTool(ToolIntent(capability=Capability.READ)),
                CallTool(ToolIntent(capability=Capability.EDIT)),
                CallTool(ToolIntent(capability=Capability.VCS)),
                Finish("recorded"),
            ]
        ),
    )
    assert first.finalize_sha == "abc1234"

    second = _runtime(ledger).run(
        _calc_spec(),
        ScriptedStrategy(
            [
                CallTool(ToolIntent(capability=Capability.READ)),
                Finish("read only"),
            ]
        ),
    )
    assert second.accepted is True
    assert second.finalize_sha is None


def test_claim_resolution_is_reported_not_hidden() -> None:
    ledger = Ledger.in_memory("task-1")
    lie = Claim(
        id="claim-lie",
        kind=PropositionKind.FILE_CHANGED,
        target="calc/add.py",
        source=ClaimSource.LLM,
    )
    result = _runtime(ledger).run(
        _calc_spec(), ScriptedStrategy([Finish("fixed", claims=(lie,))])
    )

    assert result.accepted is True
    assert result.evidence_status.value == "contradicted"
    assert result.resolutions
    assert result.resolutions[0].status is ResolutionStatus.UNRESOLVED


class BadRollbackFinalizer(BadFinalizer):
    def rollback(self, commit_sha: str) -> tuple[bool, str]:
        self.rolled_back.append(commit_sha)
        return False, "worktree is locked"


def test_failed_delivery_rollback_blocks_with_debt() -> None:
    ledger = Ledger.in_memory("task-1")
    finalizer = BadRollbackFinalizer()
    runtime = _runtime(ledger, finalizer=finalizer)

    result = runtime.run(
        _calc_spec(),
        ScriptedStrategy(
            [
                SubmitPlan(_plan()),
                CallTool(ToolIntent(capability=Capability.EDIT)),
                CallTool(ToolIntent(capability=Capability.VERIFY)),
                Finish("done"),
            ]
        ),
    )

    # The residue is disclosed with a CONTRADICTED label; the turn completes.
    assert result.accepted is True
    assert result.evidence_status.value == "contradicted"
    assert any(item.obligation.id == "delivery-rollback" for item in result.debt)
    assert any(
        event.kind is EventKind.DELIVERY_ATTEMPTED
        and event.payload.get("status") == "rollback_failed"
        for event in ledger.read()
    )


class RaisingFinalizer(FakeFinalizer):
    def finalize(self, **kwargs):
        self.calls += 1
        del kwargs
        raise RuntimeError("finalizer exploded")


class RejectedFinalizer(FakeFinalizer):
    def finalize(self, **kwargs):
        self.calls += 1
        del kwargs
        return type(
            "Outcome",
            (),
            {
                "accepted": False,
                "created": False,
                "commit_sha": None,
                "files": (),
                "reason": "rejected by test",
            },
        )()


class NoRollbackFinalizer(BadFinalizer):
    rollback = None


class RaisingRollbackFinalizer(BadFinalizer):
    def rollback(self, commit_sha: str) -> tuple[bool, str]:
        raise RuntimeError("rollback exploded")


def _run_finish(finalizer, *, workspace: Path | None = None):
    spec = _calc_spec()
    if workspace is None:
        ledger = Ledger.in_memory(spec.task_id)
    else:
        spec = replace(spec, workspace=str(workspace))
        ledger = Ledger(workspace / f"{spec.task_id}.jsonl", spec.task_id)
    runtime = _runtime(ledger, finalizer=finalizer)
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


@pytest.mark.parametrize(
    ("finalizer_cls", "attempts", "rolled_back"),
    [
        (BadRollbackFinalizer, ["intent", "rollback_failed"], False),
        (RaisingRollbackFinalizer, ["intent"], False),
        (NoRollbackFinalizer, ["intent"], False),
        (BadFinalizer, ["intent", "rolled_back"], True),
    ],
)
def test_rollback_gate_with_and_without_snapshot(
    tmp_path: Path, capsys, finalizer_cls, attempts, rolled_back: bool
) -> None:
    from xenon.harness.runner import write_result
    from xenon.mcp.server import McpServer
    from xenon.report import main

    ledger, result = _run_finish(finalizer_cls(), workspace=tmp_path)
    # A missing rollback_failed event does not mean the rollback succeeded.
    events = ledger.read(EventKind.DELIVERY_ATTEMPTED)
    assert [event.payload["status"] for event in events] == attempts
    debt = {item.obligation.id for item in result.debt}
    assert debt == ({"finalize"} if rolled_back else {"finalize", "delivery-rollback"})

    path = ledger.path
    assert path is not None
    original = path.read_bytes()
    last_hash = ledger.verify().last_hash
    server = McpServer(workspace=str(tmp_path))
    for with_snapshot in (False, True):
        if with_snapshot:
            with path.with_suffix(".result.json").open("w", encoding="utf-8") as stream:
                write_result(result, stream)

        assert main([str(path), "--strict", "--json"]) == 1
        report = json.loads(capsys.readouterr().out)
        assert path.read_bytes() == original
        remote = json.loads(server.dispatch("xenon_evidence", {"ledger": str(path)}))
        assert path.read_bytes() == original
        assert remote["scope"]["kind"] == "task"
        for key in ("status", "integrity", "gate", "gaps"):
            assert remote[key] == report[key]

        assert report["status"]["delivered"] is rolled_back
        assert report["status"]["answer_verified"] is False
        assert report["gate"]["decision"] == ("warn" if rolled_back else "block")
        assert report["integrity"]["last_hash"] == last_hash
        assert {gap["id"] for gap in report["gaps"]} == debt
        snapshot = report["integrity"]["snapshot"]
        if not with_snapshot:
            assert snapshot["status"] == "absent"
        elif rolled_back:
            assert snapshot["status"] == "consistent"
        else:
            assert snapshot["status"] == "conflict"
            assert set(snapshot["conflicts"]) == {"accepted", "evidence_status"}


def test_finalizer_exception_opens_debt() -> None:
    ledger, result = _run_finish(RaisingFinalizer())

    assert result.accepted is True
    assert any(item.obligation.id == "finalizer" for item in result.debt)
    assert any(
        event.kind is EventKind.DELIVERY_ATTEMPTED
        and event.payload.get("status") == "intent"
        for event in ledger.read()
    )


def test_finalizer_rejection_opens_debt() -> None:
    ledger, result = _run_finish(RejectedFinalizer())

    assert result.accepted is True
    assert any(item.obligation.id == "finalizer" for item in result.debt)
    assert any(
        event.kind is EventKind.DELIVERY_ATTEMPTED
        and event.payload.get("status") == "intent"
        for event in ledger.read()
    )


# ── 交付门自己的债不能封死重试（真实运行发现）────────────────────────
#
# 现场：finalizer 因工作区多出一个文件拒绝交付，开出 finalizer 债；下一轮
# 重新计划、模型也补了工作，但 _preflight_delivery 看到这条债就再也不调用
# finalizer —— 能解这条债的组件被它自己的债挡住，只能「带缺口交付」。
# 数据清洗任务因此永远交付不了它刚刚生成的 sales_clean.csv。


def _runtime_with_fs_write(finalizer):
    from xenon.kernel.contracts import FsWrite, ReceiptStatus
    from xenon.ledger.events import receipt_event_payload

    ledger = Ledger.in_memory("task-1")
    runtime = _runtime(ledger, finalizer=finalizer)
    runtime._spec = _calc_spec()
    runtime._phase = TaskPhase.RUNNING
    receipt = ToolReceipt(
        receipt_id="r1",
        call_id="c1",
        task_id="task-1",
        tool="apply_patch",
        status=ReceiptStatus.OK,
        effects=(
            FsWrite(
                paths=("calc/add.py",),
                changed=True,
                created_paths=("calc/add.py",),
            ),
        ),
    )
    ledger.append(
        EventKind.TOOL_RECEIPT,
        EventSource.TOOL,
        receipt_event_payload(receipt),
    )
    return ledger, runtime


def _finalizer_rejection() -> Verdict:
    return Verdict(
        obligation_id="finalizer",
        stage=VerificationStage.V2,
        status=VerdictStatus.VIOLATED,
        reason="worktree contains unverified paths: out.csv",
    )


def test_pre_stage_paths_and_guard_decode_once_but_recheck_disk(tmp_path, monkeypatch):
    from unittest.mock import Mock

    from xenon.kernel import controller
    from xenon.kernel.contracts import FsWrite
    from xenon.ledger.events import receipt_event_payload

    finalizer = FakeFinalizer()
    ledger, runtime = _runtime_with_fs_write(finalizer)
    runtime._spec = replace(runtime._spec, workspace=str(tmp_path))
    path = tmp_path / "calc/add.py"
    path.parent.mkdir()
    path.write_bytes(b"stale")
    write = FsWrite(
        paths=("calc/add.py",), changed=True,
        hashes={"calc/add.py": hashlib.sha256(b"fixed").hexdigest()},
    )
    receipt = ToolReceipt(
        receipt_id="r2", call_id="c2", task_id="task-1", tool="apply_patch",
        status=ReceiptStatus.OK, effects=(write,),
    )
    ledger.append(EventKind.TOOL_RECEIPT, EventSource.TOOL, receipt_event_payload(receipt))
    decode = Mock(wraps=controller.receipt_from_payload)
    monkeypatch.setattr(controller, "receipt_from_payload", decode)
    assert runtime._invoke_finalizer(()) is None
    assert finalizer.calls == 0
    assert decode.call_count == 2

    # The same ledger tip does not mean the file stayed the same.
    path.write_bytes(b"fixed")
    decode.reset_mock()
    assert runtime._invoke_finalizer(()).accepted
    assert finalizer.calls == 1
    assert decode.call_count == 2
    path.write_bytes(b"changed after staging")
    post = runtime._run_finalize()
    assert post.commit_sha == "def5678"
    assert not post.accepted and post.hash_mismatches == ("calc/add.py",)


def test_pre_stage_does_not_mix_paths_from_different_ledger_tips(monkeypatch):
    finalizer = FakeFinalizer()
    ledger, runtime = _runtime_with_fs_write(finalizer)
    original = runtime._attributed_paths

    def start_new_run():
        ledger.append(EventKind.TASK_STARTED, EventSource.RUNTIME, {"task_id": "task-1"})
        return original()

    monkeypatch.setattr(runtime, "_attributed_paths", start_new_run)
    assert runtime._invoke_finalizer(()) is None
    assert finalizer.calls == 0
    assert not ledger.read(EventKind.DELIVERY_ATTEMPTED)


def test_custom_finalize_guard_still_owns_its_ledger_read():
    from xenon.kernel.finalize import FinalizeDecision, FinalizeGuard

    class Reject(FinalizeGuard):
        def check(self, ledger, **kwargs):
            assert ledger.read(EventKind.TOOL_RECEIPT)
            self.called = True
            return FinalizeDecision(False, "custom guard")

    finalizer = FakeFinalizer()
    _, runtime = _runtime_with_fs_write(finalizer)
    guard = Reject()
    runtime._finalize = guard
    assert runtime._invoke_finalizer(()) is None
    assert guard.called and finalizer.calls == 0


def test_a_rejected_delivery_is_retried_on_the_next_finish() -> None:
    finalizer = FakeFinalizer()
    _ledger, runtime = _runtime_with_fs_write(finalizer)
    rejection = _finalizer_rejection()
    runtime._verdicts.append(rejection)
    runtime._sync_debt((rejection,))
    assert runtime._debt, "the rejection opened a debt"

    assert runtime._preflight_delivery(()) is True, (
        "the gate's own debt must not veto the attempt that settles it"
    )
    outcome = runtime._invoke_finalizer(())

    assert outcome is not None and outcome.accepted is True
    assert finalizer.calls == 1
    runtime._sync_debt(tuple(runtime._verdicts))
    assert not runtime._debt, "a successful retry closes the finalizer debt"


def test_other_debt_still_blocks_delivery() -> None:
    finalizer = FakeFinalizer()
    _ledger, runtime = _runtime_with_fs_write(finalizer)
    unrelated = Verdict(
        obligation_id="e9",
        stage=VerificationStage.V2,
        status=VerdictStatus.VIOLATED,
        reason="a real unmet obligation",
    )
    runtime._verdicts.append(unrelated)
    runtime._sync_debt((unrelated,))

    assert runtime._preflight_delivery(()) is False
    assert finalizer.calls == 0


def test_missing_rollback_capability_fails_closed() -> None:
    _ledger, result = _run_finish(NoRollbackFinalizer())

    assert result.accepted is True
    assert any(
        item.obligation.id == "delivery-rollback" for item in result.debt
    )


def test_rollback_exception_fails_closed() -> None:
    _ledger, result = _run_finish(RaisingRollbackFinalizer())

    assert result.accepted is True
    assert any(
        item.obligation.id == "delivery-rollback" for item in result.debt
    )


def test_each_tool_call_records_a_start_that_its_receipt_closes() -> None:
    """``tool_started`` and ``tool_receipt`` must share one call id."""

    ledger = Ledger.in_memory("task-1")
    runtime = _runtime(ledger)
    spec = TaskSpec(task_id="task-1", objective="verify", workspace=".")

    runtime.run(spec, _follow(_verify_plan()))

    events = ledger.read()
    starts = [item for item in events if item.kind is EventKind.TOOL_STARTED]
    receipts = [item for item in events if item.kind is EventKind.TOOL_RECEIPT]
    assert starts and receipts
    assert starts[0].payload["call_id"].startswith("call-")
    assert (
        starts[0].payload["call_id"]
        == receipts[0].payload["receipt"]["call_id"]
    )
    # A call that produced a receipt is not "interrupted".
    assert not [item for item in events if item.kind is EventKind.TOOL_INTERRUPTED]


@pytest.mark.parametrize(
    "factory, evidence, rollback",
    [
        (FakeFinalizer, "verified", None),
        (BadFinalizer, "partial", "rolled_back"),
        (BadRollbackFinalizer, "contradicted", "rollback_failed"),
    ],
)
def test_finish_event_order_and_effect_counts(factory, evidence, rollback):
    ledger = Ledger.in_memory("task-1")
    gateway, finalizer = CountingGateway(), factory()
    runtime = LoopRuntime(
        catalog=FakeCatalog(),
        gateway=gateway,
        controller=VerificationController(),
        ledger=ledger,
        finalizer=finalizer,
    )
    result = runtime.run(
        _calc_spec(),
        ScriptedStrategy(
            [
                SubmitPlan(_plan()),
                CallTool(ToolIntent(capability=Capability.EDIT)),
                CallTool(ToolIntent(capability=Capability.VERIFY)),
                Finish("done"),
            ]
        ),
    )
    assert ledger.verify().valid
    assert result.accepted and result.evidence_status.value == evidence
    assert (gateway.calls, finalizer.calls) == (2, 1)
    fields = {
        EventKind.TOOL_RECEIPT: "receipt",
        EventKind.AUDIT_REPORTED: "scope",
        EventKind.DELIVERY_ATTEMPTED: "status",
        EventKind.CONTROL_DECISION: "kind",
        EventKind.DELIVERED: None,
        EventKind.FINALIZED: None,
    }
    sequence = []
    for event in ledger.read():
        if event.kind not in fields:
            continue
        value = event.payload.get(fields[event.kind])
        if event.kind is EventKind.TOOL_RECEIPT:
            value = value["tool"]
        sequence.append((event.kind.value, value))
    expected = [
        ("tool_receipt", "mutate"),
        ("tool_receipt", "check"),
        ("audit_reported", "preflight"),
        ("delivery_attempted", "intent"),
        ("tool_receipt", "finalizer"),
        ("audit_reported", "final"),
        ("control_decision", "block" if rollback else "deliver"),
    ]
    if rollback:
        expected.append(("delivery_attempted", rollback))
    if rollback != "rollback_failed":
        expected.extend([("delivered", None), ("finalized", None)])
    assert sequence == expected


def test_retry_scope_uses_latest_violations_and_respects_controller_order():
    from xenon.kernel.contracts import ControlDecision, ControlDecisionKind, Debt
    from xenon.kernel.runtime import _actionable_plan_gaps, _latest_verdict_map

    def verdict(key, status=VerdictStatus.VIOLATED):
        return Verdict(key, VerificationStage.V2, status)

    latest = _latest_verdict_map(
        [
            verdict("a"),
            verdict("resolved"),
            verdict("b"),
            verdict("unknown", VerdictStatus.UNVERIFIABLE),
            verdict("resolved", VerdictStatus.SATISFIED),
        ]
    )
    debt = [
        Debt(Obligation(key, PropositionKind.FILE_CHANGED), "missing")
        for key in ("a", "b", "resolved", "unknown", "absent")
    ]
    for kind in ControlDecisionKind:
        decision = ControlDecision(
            kind, obligation_ids=("b", "resolved", "a", "unknown", "absent")
        )
        eligible = kind in (ControlDecisionKind.BLOCK, ControlDecisionKind.ABSTAIN)
        assert _actionable_plan_gaps(decision, latest, debt) == (
            ["b", "a"] if eligible else []
        )
        fallback = ControlDecision(kind)
        assert _actionable_plan_gaps(fallback, latest, debt) == (
            ["a", "b"] if eligible else []
        )
        narrowed = ControlDecision(kind, obligation_ids=("resolved",))
        assert _actionable_plan_gaps(narrowed, latest, debt) == []


def test_releasing_exhausted_step_does_not_consume_next_step():
    from xenon.kernel.contracts import ReleaseStep

    ledger = Ledger.in_memory("task-1")
    first, second = _plan().steps[:2]
    spec = replace(_calc_spec(), budget=Budget(max_repair_attempts=0))
    _runtime(ledger).run(
        spec,
        ScriptedStrategy(
            [
                SubmitPlan(PlanProposal(steps=(first, second))),
                ReleaseStep("unable to edit"),
                CallTool(ToolIntent(capability=Capability.VERIFY)),
                Finish("done"),
            ]
        ),
    )
    released = [
        e.step_id
        for e in ledger.read(EventKind.CONTROL_DECISION)
        if e.payload.get("decision") == "release_step_with_gaps"
    ]
    assert released == ["1"]
    assert [e.step_id for e in ledger.read(EventKind.TOOL_STARTED)] == ["2"]


def test_finalizer_runs_one_preflight_and_respects_custom_controller():
    from unittest.mock import patch

    class CustomController(VerificationController):
        def audit(self, claim, ledger, debt):
            self.audited = claim.id
            return super().audit(claim, ledger, debt)

    controller = CustomController()
    finalizer = FakeFinalizer()
    runtime = LoopRuntime(
        catalog=FakeCatalog(),
        gateway=FakeGateway(),
        controller=controller,
        ledger=Ledger.in_memory("task-1"),
        finalizer=finalizer,
    )
    claim = Claim(id="edit", kind=PropositionKind.FILE_CHANGED, target="calc/add.py")
    strategy = ScriptedStrategy(
        [
            CallTool(ToolIntent(capability=Capability.EDIT, targets=("calc/add.py",))),
            Finish("done", claims=(claim,)),
        ]
    )
    with patch.object(
        runtime, "_preflight_delivery", wraps=runtime._preflight_delivery
    ) as check:
        runtime.run(_calc_spec(), strategy)
    assert finalizer.calls == 1
    assert controller.audited == "edit"
    assert check.call_count == 1
