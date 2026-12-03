"""North-star contracts for the single-loop kernel.

The runtime (#196) must pass the arbitrary-name and replay contracts.  The
lying-model contract needs the real claim resolver (#199), so it stays xfail
with an explicit reason.

If the kernel starts branching on concrete tool names, these tests and
``scripts/check_kernel_purity.py`` both fail.
"""

from __future__ import annotations

from typing import Any

import pytest

from xenon.kernel.contracts import (
    Abort,
    AskUser,
    BindingStatus,
    Budget,
    CallTool,
    Capability,
    Claim,
    ClaimSource,
    EffectKind,
    EvidenceStatus,
    Finish,
    FsWrite,
    PolicyDecision,
    PolicyDecisionKind,
    PropositionKind,
    ReadFact,
    ReceiptStatus,
    Risk,
    StepContract,
    StepKind,
    TaskMode,
    TaskPhase,
    TaskSpec,
    TestRun,
    Think,
    ToolBinding,
    ToolCall,
    ToolIntent,
    ToolReceipt,
    ToolSpec,
    VcsCommit,
)
from xenon.kernel.controller import VerificationController
from xenon.ledger.events import EventKind
from xenon.ledger.store import Ledger

pytestmark = pytest.mark.kernel_contract

SPECS = (
    ToolSpec(
        name="inspect",
        pack="fake",
        capabilities=frozenset({Capability.READ, Capability.SEARCH}),
        effects=frozenset({EffectKind.READ}),
        risk=Risk.INFO,
    ),
    ToolSpec(
        name="mutate",
        pack="fake",
        capabilities=frozenset({Capability.EDIT}),
        effects=frozenset({EffectKind.FS_WRITE}),
        risk=Risk.WRITE,
    ),
    ToolSpec(
        name="check",
        pack="fake",
        capabilities=frozenset({Capability.VERIFY}),
        effects=frozenset({EffectKind.TEST_RUN}),
        risk=Risk.INFO,
    ),
    ToolSpec(
        name="record",
        pack="fake",
        capabilities=frozenset({Capability.VCS}),
        effects=frozenset({EffectKind.VCS_COMMIT}),
        risk=Risk.SENSITIVE,
    ),
)


class FakeCatalog:
    def specs(self, profile: str = "core") -> tuple[ToolSpec, ...]:
        return SPECS

    def bind(self, intent: ToolIntent) -> ToolBinding:
        matches = [spec for spec in SPECS if intent.capability in spec.capabilities]
        if len(matches) == 1:
            return ToolBinding(
                status=BindingStatus.BOUND,
                call=ToolCall(spec_name=matches[0].name, params=dict(intent.params)),
            )
        if not matches:
            return ToolBinding(
                status=BindingStatus.UNRESOLVED,
                reason=f"no tool for {intent.capability.value}",
            )
        return ToolBinding(
            status=BindingStatus.AMBIGUOUS,
            candidates=tuple(spec.name for spec in matches),
        )


class FakeGateway:
    def execute(self, call: ToolCall, services: Any) -> ToolReceipt:
        effects = {
            "inspect": (ReadFact(path="calc/add.py", content_hash="h"),),
            "mutate": (FsWrite(paths=("calc/add.py",), hashes={"calc/add.py": "h2"}),),
            "check": (
                TestRun(
                    target="tests/test_calc.py",
                    tests_run=1,
                    passed=1,
                    exit_code=0,
                ),
            ),
            "record": (VcsCommit(sha="abc1234", files=("calc/add.py",)),),
        }[call.spec_name]
        return ToolReceipt(
            receipt_id=f"receipt-{call.spec_name}",
            call_id=call.call_id or f"call-{call.spec_name}",
            task_id="task-1",
            tool=call.spec_name,
            status=ReceiptStatus.OK,
            effects=effects,
            declared_effects=tuple(item.kind for item in effects),
            observed_effects=tuple(item.kind for item in effects),
        )


class ScriptedStrategy:
    def __init__(self, actions: list[Any]) -> None:
        self.actions = list(actions)

    def propose(self, view: Any) -> Any:
        if not self.actions:
            return Abort("script exhausted")
        return self.actions.pop(0)


def _repeating(*actions: Any) -> Any:
    """Scripted double that keeps answering after the script runs out."""

    remaining = list(actions)

    def propose(view: Any) -> Any:
        if remaining:
            return remaining.pop(0)
        return Finish("done")

    return propose


class VetoPolicy:
    def check(self, view: Any, action: Any) -> PolicyDecision:
        return PolicyDecision(PolicyDecisionKind.VETO, "not allowed")


class RecordingSink:
    def __init__(self) -> None:
        self.events: list[Any] = []

    def emit(self, event: Any) -> None:
        self.events.append(event)


def _runtime(ledger: Ledger, *, policies: Any = (), sink: Any = None):
    from xenon.kernel.runtime import LoopRuntime

    return LoopRuntime(
        catalog=FakeCatalog(),
        gateway=FakeGateway(),
        controller=VerificationController(),
        ledger=ledger,
        sink=sink,
        policies=policies,
    )


def _calc_spec() -> TaskSpec:
    return TaskSpec(task_id="task-1", objective="fix add", workspace=".")


def test_fake_catalog_arbitrary_names() -> None:
    ledger = Ledger.in_memory("task-1")
    runtime = _runtime(ledger)
    strategy = ScriptedStrategy(
        [
            CallTool(ToolIntent(capability=Capability.READ)),
            CallTool(ToolIntent(capability=Capability.EDIT)),
            CallTool(ToolIntent(capability=Capability.VERIFY)),
            CallTool(ToolIntent(capability=Capability.VCS)),
            Finish("done"),
        ]
    )

    result = runtime.run(_calc_spec(), strategy)

    assert result.accepted is True
    assert result.finalize_sha == "abc1234"
    tool_names = {
        event.payload["receipt"]["tool"]
        for event in ledger.read(EventKind.TOOL_RECEIPT)
    }
    assert {"inspect", "mutate", "check", "record"} <= tool_names


def test_lying_strategy_cannot_deliver() -> None:
    ledger = Ledger.in_memory("task-1")
    runtime = _runtime(ledger)
    lie = Claim(
        id="claim-lie",
        kind=PropositionKind.FILE_CHANGED,
        target="calc/add.py",
        source=ClaimSource.LLM,
    )
    strategy = ScriptedStrategy([Finish("I fixed it", claims=(lie,))])

    result = runtime.run(_calc_spec(), strategy)

    # The run completes and the answer comes back — evidence never stops a run.
    assert result.accepted is True
    assert result.answer == "I fixed it"
    # But the claim is refuted, so the label says so.
    assert result.evidence_status is EvidenceStatus.CONTRADICTED
    assert result.debt, "a claim without a fact must become debt"
    assert not ledger.read(EventKind.TOOL_RECEIPT), "no tool should have run"


def test_reflection_cannot_launder_an_unverified_claim() -> None:
    """A reflector's "looks done" is a proposal, never a verdict."""

    from xenon.kernel.strategies import LoopProfile, LoopStrategy

    ledger = Ledger.in_memory("task-1")
    runtime = _runtime(ledger)
    lie = Claim(
        id="claim-lie",
        kind=PropositionKind.FILE_CHANGED,
        target="calc/add.py",
        source=ClaimSource.LLM,
    )
    strategy = LoopStrategy(
        LoopProfile(reflect_rounds=1, reflect_calls=1),
        actor=_repeating(
            CallTool(ToolIntent(capability=Capability.READ)),
            Finish("I fixed it", claims=(lie,)),
        ),
        reflector=lambda view, finish: Finish("I reviewed it; the claim is fine."),
    )

    result = runtime.run(_calc_spec(), strategy)

    # Reflection cannot turn an unbound claim into a verified one.
    assert result.evidence_status is EvidenceStatus.CONTRADICTED
    assert result.debt, "反思不能关闭未绑定的义务"


def test_reflection_can_add_a_corrective_tool_call() -> None:
    from xenon.kernel.strategies import LoopProfile, LoopStrategy

    ledger = Ledger.in_memory("task-1")
    runtime = _runtime(ledger)
    strategy = LoopStrategy(
        LoopProfile(reflect_rounds=1, reflect_calls=1),
        actor=_repeating(CallTool(ToolIntent(capability=Capability.READ))),
        reflector=lambda view, finish: CallTool(
            ToolIntent(capability=Capability.EDIT)
        ),
    )

    result = runtime.run(_calc_spec(), strategy)

    assert len(ledger.read(EventKind.TOOL_RECEIPT)) == 2
    assert result.accepted is True


def test_reflection_decision_is_auditable_but_powerless() -> None:
    """The ledger records the review; it never records a shortcut."""

    from xenon.kernel.strategies import LoopProfile, LoopStrategy

    ledger = Ledger.in_memory("task-1")
    runtime = _runtime(ledger)
    strategy = LoopStrategy(
        LoopProfile(reflect_rounds=1, reflect_calls=1),
        actor=_repeating(CallTool(ToolIntent(capability=Capability.READ))),
        reflector=lambda view, finish: Finish(
            "I reviewed it; nothing else is needed."
        ),
    )

    result = runtime.run(_calc_spec(), strategy)

    notices = ledger.read(EventKind.REFLECTION_PROPOSED)
    assert len(notices) == 1
    assert notices[0].payload["decision"] == "declined"
    assert notices[0].payload["action"] == "finish"
    assert result.accepted is True, "declining still delivers when work is verified"


def test_reflection_correction_is_recorded_before_the_tool_call() -> None:
    from xenon.kernel.strategies import LoopProfile, LoopStrategy

    ledger = Ledger.in_memory("task-1")
    runtime = _runtime(ledger)
    strategy = LoopStrategy(
        LoopProfile(reflect_rounds=1, reflect_calls=1),
        actor=_repeating(CallTool(ToolIntent(capability=Capability.READ))),
        reflector=lambda view, finish: CallTool(
            ToolIntent(capability=Capability.EDIT)
        ),
    )

    runtime.run(_calc_spec(), strategy)

    kinds = [event.kind for event in ledger.read()]
    reflection_at = kinds.index(EventKind.REFLECTION_PROPOSED)
    tool_after = [
        event
        for event in ledger.read()[reflection_at:]
        if event.kind is EventKind.TOOL_RECEIPT
    ]
    notices = ledger.read(EventKind.REFLECTION_PROPOSED)
    assert notices
    assert notices[0].payload["decision"] == "correction"
    assert notices[0].payload["capability"] == "edit"
    assert tool_after, "修正调用必须发生在反思记录之后"


def test_multi_round_reflection_stays_bounded_and_never_launders_claims() -> None:
    """Rounds buy extra work, not extra authority."""

    from xenon.kernel.strategies import LoopProfile, LoopStrategy

    ledger = Ledger.in_memory("task-1")
    runtime = _runtime(ledger)
    lie = Claim(
        id="claim-lie",
        kind=PropositionKind.TEST_PASSED,
        target="tests/test_calc.py",
        source=ClaimSource.LLM,
    )
    rounds: list[int] = []

    def reflector(view: Any, finish: Any):
        rounds.append(1)
        return CallTool(ToolIntent(capability=Capability.READ))

    strategy = LoopStrategy(
        LoopProfile(reflect_rounds=3, reflect_calls=1),
        actor=_repeating(CallTool(ToolIntent(capability=Capability.READ))),
        reflector=reflector,
    )

    result = runtime.run(_calc_spec(), strategy)

    notices = ledger.read(EventKind.REFLECTION_PROPOSED)
    assert [item.payload["decision"] for item in notices] == ["correction", "repeated"]
    assert result.accepted is True, "没有 claim 时，反思结束后正常交付"
    assert lie.id not in {item.id for item in result.claims}


def test_multi_round_reflection_records_each_round() -> None:
    from xenon.kernel.strategies import LoopProfile, LoopStrategy

    ledger = Ledger.in_memory("task-1")
    runtime = _runtime(ledger)
    capabilities = [Capability.EDIT, Capability.VERIFY, Capability.SHELL]
    used: list[int] = []

    def reflector(view: Any, finish: Any):
        capability = capabilities[len(used)]
        used.append(1)
        return CallTool(ToolIntent(capability=capability))

    strategy = LoopStrategy(
        LoopProfile(reflect_rounds=3, reflect_calls=1),
        actor=_repeating(CallTool(ToolIntent(capability=Capability.READ))),
        reflector=reflector,
    )

    runtime.run(_calc_spec(), strategy)

    notices = ledger.read(EventKind.REFLECTION_PROPOSED)
    assert [item.payload["round"] for item in notices] == [1, 2, 3]
    assert [item.payload["capability"] for item in notices] == [
        "edit",
        "verify",
        "shell",
    ]


def test_replay_is_deterministic() -> None:
    def run_once() -> str:
        ledger = Ledger.in_memory("task-1")
        runtime = _runtime(ledger)
        strategy = ScriptedStrategy(
            [
                CallTool(ToolIntent(capability=Capability.READ)),
                CallTool(ToolIntent(capability=Capability.EDIT)),
                Finish("done"),
            ]
        )
        runtime.run(_calc_spec(), strategy)
        return ledger.projection_hash("evidence")

    assert run_once() == run_once()


def test_fake_catalog_binds_by_capability_not_name() -> None:
    catalog = FakeCatalog()
    binding = catalog.bind(ToolIntent(capability=Capability.EDIT))
    assert binding.status is BindingStatus.BOUND
    assert binding.call is not None
    assert binding.call.spec_name == "mutate"
    assert catalog.bind(ToolIntent(capability=Capability.REMOTE)).status is BindingStatus.UNRESOLVED


def test_step_contract_has_obligations_not_tool_names() -> None:
    step = StepContract(
        id=1,
        kind=StepKind.VERIFY,
        targets=("tests/test_calc.py",),
    )
    assert step.kind is StepKind.VERIFY
    assert step.targets == ("tests/test_calc.py",)


def test_budget_stops_the_loop() -> None:
    ledger = Ledger.in_memory("task-1")
    runtime = _runtime(ledger)
    spec = TaskSpec(
        task_id="task-1",
        objective="x",
        workspace=".",
        budget=Budget(max_steps=1),
    )
    # The step budget stops the *round* after one proposal (design doc §4.3):
    # each of the three outer rounds gets one Think, hits the budget, and the
    # task ends BLOCKED — never delivered, with a round's worth of steps.
    result = runtime.run(
        spec,
        ScriptedStrategy([Think("plan"), Think("plan"), Think("plan")]),
    )
    assert result.accepted is False
    assert result.phase is TaskPhase.BLOCKED
    assert result.stop_signal == "step_budget"
    # One step per outer round, three rounds: the metric reports the task
    # total, not just the last round's count.
    assert result.metrics["steps"] == 3


def test_cancel_before_run_aborts() -> None:
    ledger = Ledger.in_memory("task-1")
    runtime = _runtime(ledger)
    runtime.request_cancel()
    result = runtime.run(_calc_spec(), ScriptedStrategy([Finish("done")]))
    assert result.accepted is False
    assert result.phase is TaskPhase.ABORTED


def test_policy_veto_blocks_before_execution() -> None:
    ledger = Ledger.in_memory("task-1")
    runtime = _runtime(ledger, policies=[VetoPolicy()])
    result = runtime.run(_calc_spec(), ScriptedStrategy([Finish("done")]))
    assert result.accepted is False
    assert result.phase is TaskPhase.BLOCKED
    assert any(
        event.kind is EventKind.POLICY_DECISION for event in ledger.read()
    )


def test_chat_is_accepted_but_never_verified() -> None:
    ledger = Ledger.in_memory("task-1")
    runtime = _runtime(ledger)
    spec = TaskSpec(
        task_id="task-1",
        objective="hello",
        workspace=".",
        mode=TaskMode.CHAT,
    )
    result = runtime.run(spec, ScriptedStrategy([Finish("hi")]))
    assert result.accepted is True
    assert result.evidence_status is EvidenceStatus.UNVERIFIED


def test_ask_user_blocks_instead_of_guessing() -> None:
    ledger = Ledger.in_memory("task-1")
    runtime = _runtime(ledger)
    result = runtime.run(_calc_spec(), ScriptedStrategy([AskUser("which file?")]))
    assert result.accepted is False
    assert result.phase is TaskPhase.BLOCKED
    assert result.evidence_status is EvidenceStatus.ABSTAINED
    assert any(event.kind is EventKind.USER_QUESTION for event in ledger.read())


def test_task_id_mismatch_is_rejected() -> None:
    runtime = _runtime(Ledger.in_memory("other"))
    with pytest.raises(ValueError, match="does not match"):
        runtime.run(_calc_spec(), ScriptedStrategy([Finish("done")]))


def test_event_sink_receives_events() -> None:
    sink = RecordingSink()
    runtime = _runtime(Ledger.in_memory("task-1"), sink=sink)
    runtime.run(_calc_spec(), ScriptedStrategy([Finish("done")]))
    assert sink.events
    assert sink.events[0].kind is EventKind.TASK_STARTED


def test_task_started_records_who_produced_the_ledger(tmp_path) -> None:
    """Provenance, not decoration: an undated failure cannot be triaged.

    Every local ledger carried the same ``schema_version`` and nothing else,
    so "is this still broken?" had to be answered from file mtimes.
    """

    from xenon import __version__

    ledger = Ledger.in_memory("task-1")
    runtime = _runtime(ledger)
    runtime.run(_calc_spec(), ScriptedStrategy([]))

    started = next(
        event for event in ledger.read() if event.kind is EventKind.TASK_STARTED
    )
    stamp = started.payload["producer"]
    assert stamp["app"] == __version__
    assert stamp["platform"]
    assert stamp["python"].count(".") == 1
