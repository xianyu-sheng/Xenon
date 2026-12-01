"""A crashed strategy must leave its *reason* in the ledger.

Found by dogfooding the MCP server: ``xenon_run_task`` handed the caller a raw
provider string (``HTTPStatusError: Client error '402 Payment Required'``) while
the ledger recorded only ``strategy error``.  So the one question worth asking
afterwards — was it the account, the network, or our code? — was unanswerable
from the record that is supposed to be the truth.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import xenon.kernel  # noqa: F401 — ledger<->kernel import cycle
from xenon.catalog.catalog import ToolCatalog
from xenon.catalog.gateway import LegacyToolGateway
from xenon.catalog.specs import CORE_SPECS
from xenon.kernel.contracts import Budget, TaskSpec
from xenon.kernel.controller import VerificationController
from xenon.kernel.policies import PermissionPolicy
from xenon.kernel.runtime import LoopRuntime
from xenon.ledger.events import EventKind
from xenon.ledger.store import Ledger


class _Response:
    def __init__(self, status_code: int) -> None:
        self.status_code = status_code


class _PaymentRefused(Exception):
    """Shaped like ``httpx.HTTPStatusError`` without importing httpx."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.response = _Response(status_code)


class _Exploding:
    def propose(self, view: Any) -> Any:
        raise _PaymentRefused(
            402, "Client error '402 Payment Required' for url 'https://provider/v1/messages'"
        )


def _runtime(tmp_path: Path) -> tuple[LoopRuntime, Ledger]:
    (tmp_path / "hello.txt").write_text("hello\n", encoding="utf-8")
    ledger = Ledger.in_memory("t1")
    policy = PermissionPolicy(workspace=str(tmp_path))
    runtime = LoopRuntime(
        catalog=ToolCatalog(CORE_SPECS, "core"),
        gateway=LegacyToolGateway(
            specs=CORE_SPECS, workspace=tmp_path, policy=policy
        ),
        controller=VerificationController(),
        ledger=ledger,
        policies=(policy,),
    )
    return runtime, ledger


def _spec(tmp_path: Path) -> TaskSpec:
    return TaskSpec(
        task_id="t1",
        objective="read the file",
        workspace=str(tmp_path),
        budget=Budget(),
    )


def _failed_reason(ledger: Ledger) -> str:
    reasons = [
        str(event.payload.get("reason") or "")
        for event in ledger.read()
        if event.kind is EventKind.STATE_TRANSITION
        and event.payload.get("to") == "failed"
    ]
    assert reasons, "the run never recorded reaching the failed phase"
    return reasons[-1]


def test_the_failed_transition_carries_the_classified_cause(tmp_path: Path) -> None:
    runtime, ledger = _runtime(tmp_path)

    with pytest.raises(_PaymentRefused):
        runtime.run(_spec(tmp_path), _Exploding())

    reason = _failed_reason(ledger)
    # The kind decides retryability, which is what a caller acts on.
    assert reason.startswith("strategy error (llm)")
    assert "402" in reason


def test_unrecognised_failures_still_say_what_they_were(tmp_path: Path) -> None:
    runtime, ledger = _runtime(tmp_path)

    class _Weird(Exception):
        pass

    class _Boom:
        def propose(self, view: Any) -> Any:
            raise _Weird("kaboom")

    with pytest.raises(_Weird):
        runtime.run(_spec(tmp_path), _Boom())

    reason = _failed_reason(ledger)
    assert "kaboom" in reason
    assert len(reason) < 240, "a transition reason is one readable line"


def test_a_credential_in_the_message_never_reaches_the_ledger(tmp_path: Path) -> None:
    runtime, ledger = _runtime(tmp_path)

    class _Leaky:
        def propose(self, view: Any) -> Any:
            raise RuntimeError("auth failed: sk-abcdef0123456789abcdef0123456789")

    with pytest.raises(RuntimeError):
        runtime.run(_spec(tmp_path), _Leaky())

    reason = _failed_reason(ledger)
    assert "sk-abcdef0123456789" not in reason
    assert "redacted" in reason.lower()


def test_a_very_long_failure_message_is_cut_to_one_line(tmp_path: Path) -> None:
    runtime, ledger = _runtime(tmp_path)

    class _Verbose:
        def propose(self, view: Any) -> Any:
            raise RuntimeError("boom " * 200)

    with pytest.raises(RuntimeError):
        runtime.run(_spec(tmp_path), _Verbose())

    reason = _failed_reason(ledger)
    assert reason.startswith("strategy error (internal)")
    assert reason.endswith("…")
    assert len(reason) < 240
