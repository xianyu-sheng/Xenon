"""Shared kernel doubles for offline tests and the false-completion benchmark."""

from __future__ import annotations

from typing import Any

from xenon.kernel.contracts import (
    Abort,
    BindingStatus,
    Capability,
    EffectKind,
    FsWrite,
    ReadFact,
    ReceiptStatus,
    Risk,
    TaskSpec,
    TestRun,
    ToolBinding,
    ToolCall,
    ToolIntent,
    ToolReceipt,
    ToolSpec,
    VcsCommit,
)
from xenon.kernel.controller import VerificationController
from xenon.ledger.store import Ledger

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


def _runtime(ledger: Ledger, **options: Any):
    from xenon.kernel.runtime import LoopRuntime

    return LoopRuntime(
        catalog=FakeCatalog(),
        gateway=FakeGateway(),
        controller=VerificationController(),
        ledger=ledger,
        **options,
    )


def _calc_spec() -> TaskSpec:
    return TaskSpec(task_id="task-1", objective="fix add", workspace=".")
