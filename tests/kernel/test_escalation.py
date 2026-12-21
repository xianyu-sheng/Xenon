"""Turn-level capability escalation (#392).

A read-level turn maps to a read-only policy, so a task that genuinely needs the
network or a command used to simply block — and the model had to invent a
boundary to explain why (#165). ``request_escalation`` is the formal request:
the harness asks the human through the existing approval panel, an approval
becomes a one-shot grant, and a refusal blocks the task.

Acceptance, one test each:

1. approval path: a granted escalation lets the *next* call run;
2. refusal: blocked with the capability and the human's answer in the reason;
3. no approver (non-TTY): blocked immediately, reason is actionable;
4. hard rules are refused **without** prompting (push / destructive);
5. the grant is one-shot: the following identical call is refused again.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from tests.kernel.fakes import ScriptedStrategy, _runtime
from xenon.kernel.contracts import (
    CallTool,
    Capability,
    Finish,
    ReceiptStatus,
    RequestEscalation,
    TaskPhase,
    TaskSpec,
    ToolIntent,
    ToolReceipt,
)
from xenon.kernel.policies import PermissionMode, PermissionPolicy
from xenon.ledger.events import EventKind
from xenon.ledger.store import Ledger


class _Yes:
    """An approver that always says yes, and records what it was asked."""

    def __init__(self, answer: bool = True) -> None:
        self.answer = answer
        self.asked: list[tuple[str, dict]] = []
        self.last_reason = ""
        self.last_scope = ""

    def request(self, view: Any, action: Any, decision: Any) -> bool:
        self.asked.append(
            (action.intent.capability.value, dict(action.intent.params))
        )
        self.last_scope = "once"
        self.last_reason = "" if self.answer else "user rejected"
        return self.answer


class _Gateway:
    """Records every call the gateway was actually asked to execute."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.ok_after = 0

    def execute(self, call: Any, services: Any) -> ToolReceipt:
        self.calls.append(call.spec_name)
        if len(self.calls) <= self.ok_after:
            return ToolReceipt(
                receipt_id=f"r-{len(self.calls)}",
                call_id=f"c-{len(self.calls)}",
                task_id="t",
                tool=call.spec_name,
                status=ReceiptStatus.FAILED,
                error="denied by test gateway",
            )
        return ToolReceipt(
            receipt_id=f"r-{len(self.calls)}",
            call_id=f"c-{len(self.calls)}",
            task_id="t",
            tool=call.spec_name,
            status=ReceiptStatus.OK,
        )


class _BoundaryGateway(_Gateway):
    """Uses the real gateway preflight, so the refusal text is not faked."""

    def preflight(self, action: Any) -> str:
        from xenon.catalog.gateway import LegacyToolGateway

        return LegacyToolGateway.preflight(self, action)


class _ShellCatalog:
    """A catalog with a real shell tool: the granted call must reach a gateway."""

    def specs(self):
        from xenon.kernel.contracts import EffectKind, Risk, ToolSpec

        return (
            ToolSpec(
                name="run_shell",
                pack="fake",
                capabilities=frozenset({Capability.SHELL}),
                effects=frozenset({EffectKind.OPAQUE}),
                risk=Risk.SENSITIVE,
            ),
            ToolSpec(
                name="inspect",
                pack="fake",
                capabilities=frozenset({Capability.READ}),
                effects=frozenset({EffectKind.READ}),
                risk=Risk.INFO,
            ),
        )

    def bind(self, intent):
        from xenon.kernel.contracts import BindingStatus, ToolBinding, ToolCall

        name = "run_shell" if intent.capability is Capability.SHELL else "inspect"
        return ToolBinding(
            status=BindingStatus.BOUND,
            call=ToolCall(spec_name=name, params=dict(intent.params)),
        )


def _shell_runtime(ledger, policy, approver=None, gateway=None):
    from xenon.kernel.controller import VerificationController
    from xenon.kernel.runtime import LoopRuntime

    runtime = LoopRuntime(
        catalog=_ShellCatalog(),
        gateway=gateway or _Gateway(),
        controller=VerificationController(),
        ledger=ledger,
        policies=(policy,),
        approval=approver,
    )
    return runtime


def _spec(task_id: str) -> TaskSpec:
    return TaskSpec(task_id=task_id, objective="o", workspace=".")


def _escalate(command: str, reason: str = "need the network") -> RequestEscalation:
    return RequestEscalation(
        ToolIntent(capability=Capability.SHELL, params={"command": command}),
        reason,
    )


def _shell(command: str) -> CallTool:
    return CallTool(
        ToolIntent(capability=Capability.SHELL, params={"command": command})
    )


def _read_only(tmp_path) -> PermissionPolicy:
    return PermissionPolicy(
        mode=PermissionMode.READ_ONLY, workspace=str(tmp_path), allow_approval=True
    )


def _decisions(ledger) -> list[dict]:
    return [
        event.payload
        for event in ledger.read()
        if event.kind is EventKind.POLICY_DECISION
    ]


def _controls(ledger) -> list[dict]:
    return [
        event.payload
        for event in ledger.read()
        if event.kind is EventKind.CONTROL_DECISION
    ]


# ── 1. an approved escalation unblocks the call ───────────────────


def test_an_approved_escalation_lets_the_next_call_run(tmp_path) -> None:
    ledger = Ledger.in_memory("esc-ok")
    approver = _Yes(True)
    gateway = _Gateway()
    runtime = _shell_runtime(ledger, _read_only(tmp_path), approver, gateway)

    result = runtime.run(
        _spec("esc-ok"),
        ScriptedStrategy([_escalate("curl -s wttr.in"), _shell("curl -s wttr.in")]),
    )

    # The human was asked exactly once, for the exact command.
    assert approver.asked == [("shell", {"command": "curl -s wttr.in"})]
    # The call actually reached the gateway after the grant.
    assert gateway.calls, "the granted call must execute"
    # The decision is in the ledger, so a replay can explain it.
    assert any(item.get("escalation") for item in _decisions(ledger) + [
        event.payload
        for event in ledger.read()
        if event.kind is EventKind.USER_APPROVAL
    ])
    assert result.phase is not TaskPhase.BLOCKED


# ── 2. a refusal blocks with the capability and the answer ────────


def test_a_refused_escalation_blocks_with_the_reason(tmp_path) -> None:
    ledger = Ledger.in_memory("esc-no")
    approver = _Yes(False)
    runtime = _runtime(ledger, policies=(_read_only(tmp_path),))
    runtime._approval = approver

    result = runtime.run(_spec("esc-no"), ScriptedStrategy([_escalate("curl x")]))

    assert result.accepted is False
    assert result.phase is TaskPhase.BLOCKED
    approvals = [
        event.payload
        for event in ledger.read()
        if event.kind is EventKind.USER_APPROVAL
    ]
    assert approvals and approvals[0]["approved"] is False
    assert approvals[0]["escalation"] is True
    reasons = " ".join(str(item.get("reason")) for item in _decisions(ledger))
    assert "shell" in reasons and "user rejected" in reasons


# ── 3. no approver: fail closed, and do not kill the task ───────


def test_no_approver_fails_closed_with_an_actionable_reason(tmp_path) -> None:
    """The call never runs; the task does not die for lack of a channel.

    Blocking here read as "the environment said no" and threw away the steps
    already taken: 23 of the 24 multi-step runs on the reference machine that
    never delivered ended on this path, most of them with the work already
    correct and only `pytest` left.  A refusal is an outcome of *this action*
    (#423); a missing approver is a property of the environment, not a verdict
    on the goal.
    """

    ledger = Ledger.in_memory("esc-notty")
    gateway = _Gateway()
    runtime = _shell_runtime(ledger, _read_only(tmp_path), None, gateway)

    result = runtime.run(
        _spec("esc-notty"), ScriptedStrategy([_escalate("curl x"), _shell("curl x")])
    )

    assert result.accepted is False
    assert gateway.calls == [], "nothing may execute without an approver"
    controls = _controls(ledger)
    refused = [item for item in controls if item.get("decision") == "refuse"]
    assert refused and refused[0]["cause"] == "needs_approver"
    assert "no interactive terminal" in str(refused[0]["reason"])
    assert refused[0]["continued"] is True
    # The refusal is not the end of the run: the next action is still handled.
    assert result.phase is not TaskPhase.BLOCKED
    assert len(_controls(ledger)) >= 2, "the loop kept going after the refusal"


# ── 4. hard rules are refused without prompting ──────────────────


def test_push_escalation_asks_the_human(tmp_path) -> None:
    """#414: push is a human decision, not a kernel veto.

    The old contract refused a push *without asking*, on the theory that the
    finalizer owns delivery.  In practice that made Xenon stricter than the
    agent it wraps: a person asking for a push could never get one, and the
    refusal could not be overridden by the very human who wanted it.
    """
    ledger = Ledger.in_memory("esc-push")
    approver = _Yes(True)
    runtime = _runtime(ledger, policies=(_read_only(tmp_path),))
    runtime._approval = approver

    runtime.run(
        _spec("esc-push"), ScriptedStrategy([_escalate("git push origin main")])
    )

    assert approver.asked, "a push must reach the human"
    recorded = [
        event.payload
        for event in ledger.read()
        if event.kind is EventKind.USER_APPROVAL
    ]
    assert recorded and recorded[0]["approved"] is True
    everything = " ".join(str(event.payload) for event in ledger.read())
    assert "never approvable" not in everything, (
        "the kernel must not overrule the human's answer"
    )


def test_destructive_escalation_asks_the_human(tmp_path) -> None:
    """#414: same rule for destructive commands — ask, then obey."""
    ledger = Ledger.in_memory("esc-rm")
    approver = _Yes(True)
    runtime = _runtime(ledger, policies=(_read_only(tmp_path),))
    runtime._approval = approver

    runtime.run(
        _spec("esc-rm"), ScriptedStrategy([_escalate("rm -rf /tmp/x")])
    )

    assert approver.asked, "a destructive command must reach the human"
    everything = " ".join(str(event.payload) for event in ledger.read())
    assert "never approvable" not in everything


def test_plan_only_never_asks(tmp_path) -> None:
    """A plan turn must stay side-effect free: the loop refuses any non-plan
    action before dispatch, so escalation cannot even reach the approver."""
    from xenon.kernel.contracts import TaskMode

    ledger = Ledger.in_memory("esc-plan")
    approver = _Yes(True)
    runtime = _runtime(ledger, policies=(_read_only(tmp_path),))
    runtime._approval = approver

    result = runtime.run(
        TaskSpec(
            task_id="esc-plan",
            objective="plan only",
            workspace=str(tmp_path),
            mode=TaskMode.PLAN,
        ),
        ScriptedStrategy([_escalate("curl x")]),
    )

    assert result.accepted is False
    assert approver.asked == [], "plan mode must not prompt for execution"
    transitions = " ".join(
        str(event.payload.get("reason"))
        for event in ledger.read()
        if event.kind is EventKind.STATE_TRANSITION
    )
    assert "plan-only task requires a plan proposal" in transitions


# ── 5. the grant is one-shot ─────────────────────────────────────


def test_the_grant_is_consumed_by_exactly_one_call(tmp_path) -> None:
    ledger = Ledger.in_memory("esc-once")
    approver = _Yes(True)
    gateway = _Gateway()
    runtime = _shell_runtime(ledger, _read_only(tmp_path), approver, gateway)

    result = runtime.run(
        _spec("esc-once"),
        ScriptedStrategy(
            [
                _escalate("curl -s wttr.in"),
                _shell("curl -s wttr.in"),  # granted: runs
                _shell("curl -s wttr.in"),  # grant already revoked: refused
            ]
        ),
    )

    assert len(gateway.calls) == 1, "the second identical call must be refused"
    assert len(approver.asked) == 1, "and it must not silently re-prompt"
    reasons = " ".join(str(item.get("reason")) for item in _decisions(ledger))
    assert "read-only mode" in reasons
    # The refused second call no longer kills the run; the script runs out and
    # the strategy aborts.  What matters is that it never reached the gateway.
    assert result.phase is TaskPhase.ABORTED
    assert any(
        event.payload.get("decision") == "refuse"
        for event in ledger.read(EventKind.CONTROL_DECISION)
    )


# ── parser + failure paths (each one fail-closed) ────────────────


def test_the_action_kind_is_exposed() -> None:
    from xenon.kernel.contracts import ActionKind

    assert _escalate("curl x").kind is ActionKind.REQUEST_ESCALATION


def test_parser_accepts_request_escalation() -> None:
    from xenon.harness.llm import parse_action

    action = parse_action(
        {
            "action": "request_escalation",
            "capability": "shell",
            "params": {"command": "curl -s wttr.in"},
            "reason": "live weather",
        }
    )
    assert isinstance(action, RequestEscalation)
    assert action.intent.capability is Capability.SHELL
    assert action.reason == "live weather"


def test_parser_rejects_an_unknown_capability() -> None:
    import pytest

    from xenon.harness.llm import ActionParseError, parse_action

    with pytest.raises(ActionParseError):
        parse_action(
            {"action": "request_escalation", "capability": "telepathy", "reason": "r"}
        )


def test_parser_requires_a_reason() -> None:
    import pytest

    from xenon.harness.llm import ActionParseError, parse_action

    with pytest.raises(ActionParseError, match="reason is required"):
        parse_action({"action": "request_escalation", "capability": "shell"})


def test_a_policy_that_cannot_evaluate_fails_closed(tmp_path) -> None:
    ledger = Ledger.in_memory("esc-broken")
    approver = _Yes(True)

    class Broken(PermissionPolicy):
        def refuse_escalation(self, intent):
            raise RuntimeError("boom")

    policy = Broken(
        mode=PermissionMode.READ_ONLY, workspace=str(tmp_path), allow_approval=True
    )
    runtime = _shell_runtime(ledger, policy, approver)

    result = runtime.run(_spec("esc-broken"), ScriptedStrategy([_escalate("curl x")]))

    assert result.accepted is False
    assert approver.asked == [], "a broken policy must not reach the human"
    reasons = " ".join(str(item.get("reason")) for item in _decisions(ledger))
    assert "could not evaluate" in reasons


def test_a_policy_without_the_hook_is_skipped(tmp_path) -> None:
    """Custom policies predate #392; they simply have nothing to hard-refuse."""
    ledger = Ledger.in_memory("esc-plain")
    approver = _Yes(False)

    class Plain:
        def check(self, view, action):
            from xenon.kernel.contracts import PolicyDecision, PolicyDecisionKind

            return PolicyDecision(PolicyDecisionKind.ALLOW)

    runtime = _shell_runtime(ledger, Plain(), approver)

    result = runtime.run(_spec("esc-plain"), ScriptedStrategy([_escalate("curl x")]))

    assert approver.asked, "the human must still be asked"
    assert result.accepted is False


def test_an_approval_without_a_target_fails_closed(tmp_path) -> None:
    """No target means no grant: the human's yes must not become a blank cheque."""
    ledger = Ledger.in_memory("esc-notarget")
    approver = _Yes(True)
    runtime = _shell_runtime(ledger, _read_only(tmp_path), approver)

    result = runtime.run(
        _spec("esc-notarget"),
        ScriptedStrategy(
            [RequestEscalation(ToolIntent(capability=Capability.SHELL), "no params")]
        ),
    )

    assert result.accepted is False
    reasons = " ".join(str(item.get("reason")) for item in _decisions(ledger))
    assert "could not be scoped" in reasons


def test_a_granted_escalation_tells_the_model_the_exact_scope(tmp_path) -> None:
    """The granted call is bounded by its command; the model must see that."""
    from xenon.kernel.contracts import Abort

    ledger = Ledger.in_memory("esc-note")
    approver = _Yes(True)
    gateway = _Gateway()
    runtime = _shell_runtime(ledger, _read_only(tmp_path), approver, gateway)
    seen: list[tuple[str, ...]] = []

    class Spy:
        def __init__(self):
            self.step = 0

        def propose(self, view):
            seen.append(tuple(getattr(view, "notes", ()) or ()))
            self.step += 1
            if self.step == 1:
                return _escalate("curl -s wttr.in")
            if self.step == 2:
                return _shell("curl -s wttr.in")
            return Abort("done")

    runtime.run(_spec("esc-note"), Spy())

    assert any("Escalation approved for exactly this call" in " ".join(notes) for notes in seen)
    assert any("curl -s wttr.in" in " ".join(notes) for notes in seen)


def test_escalation_scope_falls_back_to_targets(tmp_path) -> None:
    """A non-shell request has no command; the scope names its targets."""
    policy = _read_only(tmp_path)
    intent = ToolIntent(
        capability=Capability.REMOTE,
        params={"tool_name": "weather:forecast", "tool_args": {}},
    )
    assert policy.escalation_scope(intent) == "weather:forecast"


def test_escalation_scope_prefers_the_command(tmp_path) -> None:
    policy = _read_only(tmp_path)
    intent = ToolIntent(
        capability=Capability.SHELL,
        params={"command": "curl -s wttr.in", "file_path": "ignored.txt"},
    )
    assert policy.escalation_scope(intent) == "curl -s wttr.in"


def test_a_broken_scope_description_does_not_fail_the_grant(tmp_path) -> None:
    """The note is cosmetic: a policy that cannot describe still grants."""
    ledger = Ledger.in_memory("esc-scope")
    approver = _Yes(True)
    gateway = _Gateway()

    class BadScope(PermissionPolicy):
        def escalation_scope(self, intent):
            raise RuntimeError("boom")

    policy = BadScope(
        mode=PermissionMode.READ_ONLY, workspace=str(tmp_path), allow_approval=True
    )
    runtime = _shell_runtime(ledger, policy, approver, gateway)

    runtime.run(
        _spec("esc-scope"), ScriptedStrategy([_escalate("curl x"), _shell("curl x")])
    )

    assert gateway.calls, "the grant must still be issued"


# ── 6. a boundary refusal names the way to ask ───────────────────


def test_a_boundary_refusal_tells_the_model_it_may_ask(tmp_path) -> None:
    """A vetoed call is a decision with a form of appeal, not a dead end.

    Real session (`.exe` count in System32): the shell call was refused by the
    read-only boundary twice and the model answered from the truncated layout
    — the user saw "这里没有弹出授权".  The next view must name
    ``request_escalation`` and the exact call.
    """

    ledger = Ledger.in_memory("esc-advice")
    gateway = _Gateway()
    runtime = _shell_runtime(ledger, _read_only(tmp_path), _Yes(True), gateway)
    seen: list[str] = []

    class _Capture:
        def propose(self, view: Any) -> Any:
            seen.append("\n".join(getattr(view, "notes", ()) or ()))
            if len(seen) == 1:
                return _shell("Get-ChildItem -Recurse -File")
            return Finish("could not count")

    runtime.run(_spec("esc-advice"), _Capture())

    assert gateway.calls == [], "a refused call must never reach the gateway"
    assert len(seen) >= 2
    assert "request_escalation" in seen[1]
    assert "shell" in seen[1]


def test_a_step_reviewers_escalation_reaches_the_human_and_runs(tmp_path) -> None:
    """The live loop must be able to ask from inside a plan step.

    Measured run (read-only count of .py files): the step actor's ``shell``
    call was vetoed, the step reviewer proposed ``verify`` (also vetoed), the
    step was released, and the model delivered a number copied from a
    truncated layout -- the user saw "这里没有弹出授权".  The reviewer is the
    phase that gets a say after a step actor finishes, so its escalation has
    to reach the approval panel and the granted call has to actually run.
    """

    from xenon.kernel.contracts import Finish, PlanProposal, StepContract, StepKind
    from xenon.kernel.strategies import LoopProfile, LoopStrategy

    command = "(Get-ChildItem *.py).Count"
    ledger = Ledger.in_memory("esc-step")
    approver = _Yes(True)
    gateway = _Gateway()
    runtime = _shell_runtime(ledger, _read_only(tmp_path), approver, gateway)

    step = StepContract(
        id=1,
        kind=StepKind.EXECUTE,
        intent=_shell(command).intent,
        targets=(".",),
    )
    proposals = {"n": 0}

    def step_actor(view: Any, active: Any, calls: int) -> Any:
        proposals["n"] += 1
        # 1: the refused call; 2: give up on the step; 3: the granted call.
        return _shell(command) if proposals["n"] in (1, 3) else Finish("step done")

    reviewed: list[int] = []

    def step_reviewer(view: Any, active: Any, action: Any) -> Any:
        reviewed.append(getattr(active, "id", 0))
        return _escalate(command, "listing files needs the shell")

    strategy = LoopStrategy(
        LoopProfile(plan=True, step_scope=True, step_reflect=True),
        actor=lambda view: Finish("done"),
        step_actor=step_actor,
        planner=lambda view: PlanProposal(steps=(step,)),
        step_reviewer=step_reviewer,
    )

    result = runtime.run(_spec("esc-step"), strategy)

    assert reviewed == [1], "the step reviewer must be consulted once"
    assert approver.asked == [("shell", {"command": command})]
    assert gateway.calls == ["run_shell"], "the granted call must execute"
    assert result.phase is not TaskPhase.BLOCKED
    approvals = [
        event.payload
        for event in ledger.read()
        if event.kind is EventKind.USER_APPROVAL
    ]
    assert approvals and approvals[0]["escalation"] is True
    assert approvals[0]["approved"] is True


def test_an_escalation_the_tool_always_refuses_never_reaches_the_human(
    tmp_path,
) -> None:
    """An approval cannot make the tool boundary run a call it forbids.

    Measured run (read-only count of ``.txt`` files): the model asked to run
    ``python -c ...``, the human approved, and the receipt said "blocked by the
    host security filter".  The model re-asked twice, the refusal cap blocked
    the turn, and the answer was empty.  The tool's own boundary is asked
    *before* the human: a call it always refuses is turned back with the
    alternative it names, and the loop may still take another route.
    """

    ledger = Ledger.in_memory("esc-boundary")
    approver = _Yes(True)
    gateway = _BoundaryGateway()
    runtime = _shell_runtime(ledger, _read_only(tmp_path), approver, gateway)

    result = runtime.run(
        _spec("esc-boundary"),
        ScriptedStrategy(
            [
                _escalate('python -c "print(6*7)"'),
                # The route the refusal's advice names: a listing command.
                _escalate("Get-ChildItem -Path . -File"),
                _shell("Get-ChildItem -Path . -File"),
            ]
        ),
    )

    # Only the runnable call was ever put in front of the human.
    assert approver.asked == [("shell", {"command": "Get-ChildItem -Path . -File"})]
    boundary = [
        item for item in _controls(ledger) if "tool boundary refuses" in str(item.get("reason"))
    ]
    assert boundary, "the tool boundary refusal must be in the ledger"
    assert boundary[0]["decision"] == "refuse"
    assert boundary[0]["continued"] is True, "the loop must be allowed to reroute"
    assert gateway.calls == ["run_shell"], "the runnable call must still execute"
    assert result.phase is not TaskPhase.BLOCKED


def test_repeated_boundary_refusals_still_stop_the_turn(tmp_path) -> None:
    """Continuing after a refusal is not permission to loop forever."""

    ledger = Ledger.in_memory("esc-boundary-loop")
    approver = _Yes(True)
    runtime = _shell_runtime(
        ledger, _read_only(tmp_path), approver, _BoundaryGateway()
    )

    result = runtime.run(
        _spec("esc-boundary-loop"),
        ScriptedStrategy([_escalate('python -c "x"') for _ in range(6)]),
    )

    assert result.phase is TaskPhase.BLOCKED
    assert approver.asked == []
    refusals = [item for item in _controls(ledger) if item.get("decision") == "refuse"]
    assert refusals and refusals[-1]["continued"] is False


def _inspect(path="a.py"):
    return CallTool(ToolIntent(Capability.READ, {"path": path}))


def _ask_shell(tmp_path):
    return PermissionPolicy(
        mode=PermissionMode.AUTO_EDIT, workspace=str(tmp_path), allow_approval=True
    )


def test_declined_call_and_appeal_share_one_prompt_even_after_progress(tmp_path):
    for retry in (_shell("echo a"), _escalate("echo a", "different reason")):
        ledger = Ledger.in_memory("decline")
        approver = _Yes(False)
        gateway = _Gateway()
        runtime = _shell_runtime(ledger, _ask_shell(tmp_path), approver, gateway)
        result = runtime.run(
            _spec("decline"),
            ScriptedStrategy([_shell("echo a"), _inspect(), retry, Finish("gap")]),
        )
        assert result.answer == "gap"
        assert gateway.calls == ["inspect"]
        assert len(approver.asked) == len(ledger.read(EventKind.USER_APPROVAL)) == 1
        refusals = [e for e in _controls(ledger) if e.get("decision") == "refuse"]
        assert len(refusals) == 2
        assert refusals[-1]["cause"] == "previously_declined"
        assert refusals[-1]["refusal_count"] == 2
        assert refusals[-1]["refusals_since_progress"] == 1
        assert runtime.status_snapshot()["refusal_total"] == 2
        assert ledger.verify().valid


def test_denial_does_not_cover_other_commands_or_later_runs(tmp_path):
    original = _shell("echo a")
    for other in (
        _shell("echo b"),
        CallTool(replace(original.intent, targets=("note.txt",))),
        CallTool(replace(original.intent, prefer="run_shell")),
    ):
        ledger = Ledger.in_memory("scope")
        approver = _Yes(False)
        gateway = _Gateway()
        runtime = _shell_runtime(ledger, _ask_shell(tmp_path), approver, gateway)
        runtime.run(
            _spec("scope"),
            ScriptedStrategy([original, other, Finish("gap")]),
        )
        assert len(approver.asked) == 2
        assert not gateway.calls
        approver.answer = True
        runtime.run(_spec("scope"), ScriptedStrategy([_shell("echo a"), Finish("ok")]))
        assert len(approver.asked) == 3
        assert gateway.calls == ["run_shell"]


def test_policy_cap_counts_only_refusals_since_new_information(tmp_path):
    ledger = Ledger.in_memory("progress")
    gateway = _Gateway()
    runtime = _shell_runtime(ledger, _read_only(tmp_path), _Yes(), gateway)
    result = runtime.run(
        _spec("progress"),
        ScriptedStrategy([
            _shell("echo a"), _shell("echo b"), _inspect(),
            _shell("echo c"), Finish("read instead"),
        ]),
    )
    assert result.answer == "read instead"
    assert gateway.calls == ["inspect"]
    refusals = [e for e in _controls(ledger) if e.get("decision") == "refuse"]
    assert [r["refusals_since_progress"] for r in refusals] == [1, 2, 1]
    assert [r["refusal_count"] for r in refusals] == [1, 2, 3]


def test_repeated_information_does_not_reset_policy_cap(tmp_path):
    ledger = Ledger.in_memory("stalled")
    gateway = _Gateway()
    runtime = _shell_runtime(ledger, _read_only(tmp_path), _Yes(), gateway)
    result = runtime.run(
        _spec("stalled"),
        ScriptedStrategy([_inspect(), _shell("echo a"), _inspect(),
                          _shell("echo b"), _shell("echo c"), Finish("unreachable")]),
    )
    assert result.phase is TaskPhase.BLOCKED
    assert gateway.calls == ["inspect", "inspect"]


def test_repeat_denial_still_stops_without_fabricating_user_votes(tmp_path):
    ledger = Ledger.in_memory("stuck")
    approver = _Yes(False)
    gateway = _Gateway()
    runtime = _shell_runtime(ledger, _ask_shell(tmp_path), approver, gateway)
    result = runtime.run(
        _spec("stuck"), ScriptedStrategy([_shell("echo a")] * 5)
    )
    assert result.phase is TaskPhase.BLOCKED
    assert not gateway.calls
    assert len(approver.asked) == len(ledger.read(EventKind.USER_APPROVAL)) == 1
    assert runtime.status_snapshot()["refusal_total"] == 3
