"""Headless harness runner (#203).

This is the first production-shaped entry into the kernel: real workspace, real
ToolExecutor, durable ledger, permission policy and finalizer.  It intentionally
does not import the REPL or legacy engines; the REPL migration is a later step.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence, TextIO

from xenon.catalog.catalog import build_catalog
from xenon.catalog.finalizer import GitFinalizer
from xenon.catalog.gateway import LegacyToolGateway
from xenon.catalog.worktree import GitWorktreeProbe
from xenon.harness.learning import LearningGateway
from xenon.harness.plan import HarnessPlan
from xenon.harness.sink import JsonlSink
from xenon.kernel.contracts import (
    Budget,
    PlanProposal,
    PropositionKind,
    TaskMode,
    TaskResult,
    TaskSpec,
    ToolSpec,
    WriteScope,
)
from xenon.kernel.controller import VerificationController
from xenon.kernel.policies import PermissionMode, PermissionPolicy
from xenon.kernel.protocols import ApprovalProvider, Strategy
from xenon.kernel.runtime import LoopRuntime
from xenon.kernel.strategies import LoopProfile
from xenon.ledger.events import EventKind, EventSource, canonical_json
from xenon.ledger.paths import ledger_root
from xenon.ledger.store import Ledger, open_shared

# Steps are the last-resort brake, not the primary one: the deterministic loop
# detector stops a stuck run, and a stalled run is stopped by time.  A complex
# task legitimately needs many steps, and a small cap turns "hard task" into
# "partial result".  1024 is large enough never to be the reason a real task
# fails, and still finite so a runaway cannot go forever.  ``0`` means no limit.
DEFAULT_MAX_STEPS = 1024


@dataclass(frozen=True, slots=True)
class HarnessRun:
    result: TaskResult
    task_id: str
    ledger_path: Path
    ledger_hash: str = ""  # Only for matching live UI hints to this ledger prefix.


def _repair_incomplete_tail(ledger: Ledger) -> None:
    """Quarantine a half-written line and record the repair in the ledger.

    The parent cannot know which call was in flight: the last event is the
    policy decision and there is no receipt for it.  So the *task* is what gets
    marked interrupted, and the repair event quotes the last unrecorded
    capability — observation, never an invented per-call receipt.
    """

    corrupt = ledger.recover_truncated()
    if corrupt is None:
        return
    last_call = ""
    for event in reversed(ledger.read()):
        if event.kind is EventKind.TOOL_RECEIPT:
            break
        if event.kind is EventKind.POLICY_DECISION:
            payload = event.payload if isinstance(event.payload, dict) else {}
            last_call = str(payload.get("capability") or payload.get("reason") or "")
            break
    ledger.append(
        EventKind.LEDGER_REPAIRED,
        EventSource.RUNTIME,
        {
            "quarantined": corrupt.name,
            "reason": "previous run left an incomplete ledger tail",
            "last_unrecorded_call": last_call,
        },
    )
    ledger.append(
        EventKind.DEBT_OPENED,
        EventSource.RUNTIME,
        {
            "obligation_id": "ledger:repaired",
            "kind": PropositionKind.REQUIREMENT_MET.value,
            "target": str(ledger.path),
            "reason": (
                "previous run was interrupted mid-write; its final call has "
                "no receipt"
            ),
        },
    )


def _reconcile_interrupted_calls(ledger: Ledger) -> None:
    """Mark calls that started but never produced a receipt.

    A ``TOOL_STARTED`` without a matching ``TOOL_RECEIPT`` means the previous
    process died inside the gateway (or the gateway raised).  Whether the side
    effect happened is unknowable from the record, so the record says exactly
    that and opens a debt.  Replaying such a call automatically could duplicate
    a write, a command or a commit; the next run must verify instead.

    Only ledgers that already contain a start are touched -- a fresh task and a
    plan awaiting approval are both no-ops.
    """

    events = ledger.read()
    pending: dict[str, Any] | None = None
    unmatched: list[dict[str, Any]] = []

    # Calls are dispatched serially: a start is closed by the next receipt (or
    # by an explicit interrupted record).  Pairing by position is exact here and
    # also tolerates a gateway that mints its own call id instead of using the
    # one it was given.
    for event in events:
        payload = event.payload if isinstance(event.payload, dict) else {}
        if event.kind is EventKind.TOOL_STARTED:
            if pending is not None:
                unmatched.append(pending)
            pending = payload
        elif event.kind is EventKind.TOOL_RECEIPT:
            pending = None
        elif event.kind is EventKind.TOOL_INTERRUPTED:
            pending = None
    if pending is not None:
        unmatched.append(pending)

    for payload in unmatched:
        call_id = str(payload.get("call_id") or "")
        if not call_id:
            continue
        tool = str(payload.get("tool") or "")
        ledger.append(
            EventKind.TOOL_INTERRUPTED,
            EventSource.RUNTIME,
            {
                "call_id": call_id,
                "tool": tool,
                "outcome": "unknown",
                "reason": "process ended before a receipt was written",
                "reconciled": True,
            },
        )
        ledger.append(
            EventKind.DEBT_OPENED,
            EventSource.RUNTIME,
            {
                "obligation_id": f"call:{call_id}",
                "kind": PropositionKind.TOOL_SUCCEEDED.value,
                "target": tool,
                "reason": (
                    "a tool call was interrupted; whether it took effect is "
                    "unknown"
                ),
            },
        )


def ledger_path_for(task_id: str, ledger_dir: str | Path | None = None) -> Path:
    """Where this task's ledger goes.

    One implementation, because a caller that reports a ledger path on failure
    (the MCP server does) must compute the same path the runner writes — two
    guesses would produce an error message pointing at a file nobody wrote.
    """

    directory = (
        Path(ledger_dir).expanduser()
        if ledger_dir is not None
        else ledger_root()
    )
    return directory / f"{task_id}.jsonl"


def _runtime_bundle(
    *,
    workspace: str | Path,
    ledger_dir: str | Path | None,
    task_id: str,
    permission: PermissionMode,
    finalize: bool,
    sink: JsonlSink | None,
    approval: ApprovalProvider | None,
    allow_approval: bool,
    approval_ttl_seconds: float,
    catalog_profile: str,
    gateway_context: Any,
    write_scope: WriteScope | None,
    extra_specs: Sequence[ToolSpec],
    tool_runtime: Any = None,
    audit_provider: Any = None,
    summary_provider: Any = None,
    session_grants: Sequence[Any] = (),
    deny_rules: Sequence[Any] = (),
    ask_rules: Sequence[Any] = (),
) -> tuple[Path, Path, Ledger, LoopRuntime, WriteScope]:
    root = Path(workspace).resolve()
    if not root.is_dir():
        raise ValueError(f"workspace is not a directory: {root}")
    directory = (
        Path(ledger_dir).expanduser()
        if ledger_dir is not None
        else ledger_root()
    )
    directory.mkdir(parents=True, exist_ok=True)
    ledger_path = ledger_path_for(task_id, ledger_dir)
    # (`mkdir` above still owns creating the default directory before the
    # first append; ``ledger_path_for`` only says where the file goes.)
    # Shared instance: the runtime and the child-lifecycle recorder must not
    # hold two cached chains for the same file (they would fork the seq).
    ledger = open_shared(ledger_path, task_id)
    # A crashed run may have left half a line; repair before anything asserts
    # the ledger is intact, and leave the repair visible in the record.
    _repair_incomplete_tail(ledger)
    # A clean EOF can still hide an interrupted call: the half-written tail is
    # only one way a process dies.  Pair starts with receipts and disclose the
    # unmatched ones before anything asserts the record is complete.
    _reconcile_interrupted_calls(ledger)
    if write_scope is None:
        # Approval resumes the recorded task. A fresh run always supplies
        # its own scope, including when reusing an existing task ID.
        write_scope = WriteScope()
        for event in reversed(ledger.read()):
            if event.kind is EventKind.TASK_STARTED:
                break
            if event.kind is EventKind.INTAKE_RECORDED:
                raw = event.payload.get("write_scope", {})
                write_scope = WriteScope(
                    allows_write=raw.get("allows_write", True) is True,
                    allowed_paths=tuple(raw.get("allowed_paths", ())),
                    protected_paths=tuple(raw.get("protected_paths", ())),
                )
                break
    def resolve_write_path(raw: str) -> Path:
        from xenon.nodes.network_security import SecurityError
        from xenon.nodes.path_targets import resolve_target_path

        try:
            return resolve_target_path(raw, cwd=root).resolve()
        except SecurityError as exc:
            raise ValueError(str(exc)) from exc

    policy = PermissionPolicy(
        write_path_resolver=resolve_write_path,
        write_scope=write_scope,
        mode=permission,
        workspace=str(root),
        allow_approval=allow_approval,
        approval_ttl_seconds=approval_ttl_seconds,
        # Session grants are the human's remembered decisions (#373).  They are
        # passed in as plain values so the kernel stays a function of its inputs;
        # the front-end owns the book and the ledger records each addition.
        grants=tuple(session_grants),
        deny_rules=tuple(deny_rules),
        ask_rules=tuple(ask_rules),
    )
    catalog = build_catalog(catalog_profile, extra_specs=extra_specs)
    gateway = LegacyToolGateway(
        specs=catalog.specs(),
        workspace=root,
        policy=policy,
        context=gateway_context,
        runtime=tool_runtime,
        catalog=catalog,
    )
    # Bind the per-task result cache.  Without it ``tool_result_read`` failed
    # with "no result cache (session not bound)" in headless runs — the model
    # was told to page a truncated result and the tool could not find it.
    executor = getattr(gateway, "_executor", None)
    if executor is not None and hasattr(executor, "set_result_store"):
        from xenon.nodes.tool_results import ToolResultStore

        executor.set_result_store(ToolResultStore(task_id))
    runtime = LoopRuntime(
        catalog=catalog,
        gateway=gateway,
        controller=VerificationController(),
        ledger=ledger,
        policies=(policy,),
        finalize=None,
        finalizer=GitFinalizer(root) if finalize else None,
        sink=sink,
        approval=approval,
        # Even without a finalizer we always want the worktree observation:
        # "no stray changes" is a question the host can answer deterministically.
        worktree_probe=GitWorktreeProbe(root),
        audit_provider=audit_provider,
        summary_provider=summary_provider,
    )
    return root, ledger_path, ledger, runtime, write_scope


def _bind_accounting(strategy: Strategy, runtime: Any) -> None:
    """Let the runtime own the token totals for the calls this strategy makes."""

    from xenon.harness.llm import bind_runtime_hooks

    bind_runtime_hooks(strategy, runtime)


def _context_window(strategy: Strategy) -> int:
    """The window the strategy's model actually has (0 when unknown)."""

    provider = getattr(strategy, "actor", None) or getattr(
        strategy, "planner", None
    )
    config = getattr(provider, "config", None)
    try:
        return int(getattr(config, "context_window", 0) or 0)
    except (TypeError, ValueError):
        return 0


def run_task(
    objective: str,
    *,
    user_objective: str = "",
    strategy: Strategy,
    workspace: str | Path = ".",
    ledger_dir: str | Path | None = None,
    task_id: str | None = None,
    permission: PermissionMode = PermissionMode.AUTO_EDIT,
    finalize: bool = True,
    max_steps: int = DEFAULT_MAX_STEPS,
    constraints: Sequence[str] = (),
    write_scope: WriteScope | None = None,
    sink: JsonlSink | None = None,
    approval: ApprovalProvider | None = None,
    allow_approval: bool = False,
    approval_ttl_seconds: float = 60.0,
    mode: TaskMode = TaskMode.AUTO,
    catalog_profile: str = "core",
    gateway_context: Any = None,
    extra_specs: Sequence[ToolSpec] = (),
    tool_runtime: Any = None,
    on_runtime: Callable[[Any], None] | None = None,
    accept_debt: bool = False,
    context_blocks: Sequence[tuple[str, str]] = (),
    stable_context: Sequence[tuple[str, str]] = (),
    expanded_tools: Sequence[str] = (),
    audit_provider: Any = None,
    parent_task_id: str = "",
    batch_id: str = "",
    max_stall_seconds: float | None = 180.0,
    session_grants: Sequence[Any] = (),
    deny_rules: Sequence[Any] = (),
    ask_rules: Sequence[Any] = (),
    lesson_store: Any = None,
    summary_provider: Any = None,
    turn_path: Sequence[str] = (),
    session_id: str = "",
    intent: str = "",
    intent_source: str = "",
) -> HarnessRun:
    """Run one objective through the kernel with an injected strategy.

    Both the deterministic plan path and the LLM path share this function, so
    ledger placement, policy, finalization and error handling cannot drift.
    """

    identifier = task_id or f"task-{uuid.uuid4().hex[:12]}"
    root, ledger_path, ledger, runtime, write_scope = _runtime_bundle(
        write_scope=write_scope or WriteScope(),
        workspace=workspace,
        ledger_dir=ledger_dir,
        task_id=identifier,
        permission=permission,
        finalize=finalize,
        sink=sink,
        approval=approval,
        allow_approval=allow_approval,
        approval_ttl_seconds=approval_ttl_seconds,
        catalog_profile=catalog_profile,
        gateway_context=gateway_context,
        extra_specs=extra_specs,
        tool_runtime=tool_runtime,
        audit_provider=audit_provider,
        session_grants=session_grants,
        deny_rules=deny_rules,
        ask_rules=ask_rules,
        summary_provider=summary_provider,
    )
    spec = TaskSpec(
        task_id=identifier,
        objective=objective,
        workspace=str(root),
        user_objective=user_objective,
        constraints=tuple(constraints),
        write_scope=write_scope,
        mode=mode,
        budget=Budget(
            max_steps=max_steps if max_steps > 0 else None,
            context_window=_context_window(strategy),
            max_stall_seconds=max_stall_seconds,
        ),
        accept_debt=accept_debt,
        context_blocks=tuple(context_blocks),
        stable_context=tuple(stable_context),
        expanded_tools=tuple(str(name) for name in expanded_tools),
        parent_task_id=parent_task_id,
        batch_id=batch_id,
        turn_path=tuple(turn_path),
        session_id=session_id,
        intent=intent,
        intent_source=intent_source,
    )
    # Self-evolution (docs/design/self-evolution.md): the gateway is the one
    # boundary.  A bounded set of active lessons rides as constraints — the
    # model *must* see them in the system prompt — and every applied lesson is
    # recorded in this task's ledger.  Empty store means no lesson noise.
    learning = LearningGateway(lesson_store)
    spec = learning.apply(spec, ledger, runtime=runtime)
    _bind_accounting(strategy, runtime)
    if on_runtime is not None:
        # A front-end needs the runtime to *write events* (steering), not to
        # mutate it: everything it can do goes through the ledger.
        on_runtime(runtime)
    result = runtime.run(spec, strategy)
    report = ledger.verify()
    if not report.valid:
        raise RuntimeError(f"ledger verification failed: {report.reason}")
    learning.commit(ledger)
    return HarnessRun(
        result=result, task_id=identifier, ledger_path=ledger_path, ledger_hash=ledger.last_hash()
    )


def resume_task(
    *,
    task_id: str,
    plan: PlanProposal,
    plan_digest: str,
    approval_id: str,
    strategy: Strategy,
    objective: str = "",
    user_objective: str = "",
    workspace: str | Path = ".",
    ledger_dir: str | Path | None = None,
    permission: PermissionMode = PermissionMode.AUTO_EDIT,
    finalize: bool = True,
    max_steps: int = DEFAULT_MAX_STEPS,
    constraints: Sequence[str] = (),
    sink: JsonlSink | None = None,
    approval: ApprovalProvider | None = None,
    allow_approval: bool = False,
    approval_ttl_seconds: float = 60.0,
    catalog_profile: str = "core",
    gateway_context: Any = None,
    extra_specs: Sequence[ToolSpec] = (),
    accept_debt: bool = False,
    context_blocks: Sequence[tuple[str, str]] = (),
    expanded_tools: Sequence[str] = (),
    session_grants: Sequence[Any] = (),
    lesson_store: Any = None,
    summary_provider: Any = None,
    tool_runtime: Any = None,
    on_runtime: Callable[[Any], None] | None = None,
) -> HarnessRun:
    """Resume an approved plan in its existing ledger.

    This is the headless counterpart of the REPL approval gate.  It never
    creates a new task id or ledger: the runtime validates the digest and
    phase before appending the execution events.
    """

    root, ledger_path, ledger, runtime, write_scope = _runtime_bundle(
        write_scope=None,
        workspace=workspace,
        ledger_dir=ledger_dir,
        task_id=task_id,
        permission=permission,
        finalize=finalize,
        sink=sink,
        approval=approval,
        allow_approval=allow_approval,
        approval_ttl_seconds=approval_ttl_seconds,
        catalog_profile=catalog_profile,
        gateway_context=gateway_context,
        extra_specs=extra_specs,
        session_grants=session_grants,
        summary_provider=summary_provider,
        tool_runtime=tool_runtime,
    )
    # The resumed task already recorded which conversation it belongs to; the
    # session-history query must keep that scoping instead of falling back to
    # "every task in this ledger directory".
    session_id = ""
    for event in ledger.read():
        if getattr(event, "kind", None) is EventKind.TASK_STARTED:
            session_id = str((getattr(event, "payload", {}) or {}).get("session_id") or "")
            break
    spec = TaskSpec(
        task_id=task_id,
        objective=objective,
        workspace=str(root),
        user_objective=user_objective,
        constraints=tuple(constraints),
        write_scope=write_scope,
        mode=TaskMode.TASK,
        budget=Budget(
            max_steps=max_steps if max_steps > 0 else None,
            context_window=_context_window(strategy),
        ),
        accept_debt=accept_debt,
        context_blocks=tuple(context_blocks),
        # A resumed plan keeps the session's expanded MCP schemas: flipping
        # them back to index rows would rewrite the tool block mid-session.
        expanded_tools=tuple(str(name) for name in expanded_tools),
        session_id=session_id,
    )
    learning = LearningGateway(lesson_store)
    spec = learning.apply(spec, ledger, runtime=runtime)
    if on_runtime is not None:
        # Same contract as ``run_task``: the front-end gets the runtime so a
        # cancel or a steering note can reach a *resumed* plan too.  Without
        # it, Ctrl+C during an approved plan's execution did nothing.
        on_runtime(runtime)
    result = runtime.resume_planned(
        spec,
        strategy,
        plan,
        plan_digest=plan_digest,
        approval_id=approval_id,
    )
    report = ledger.verify()
    if not report.valid:
        raise RuntimeError(f"ledger verification failed: {report.reason}")
    learning.commit(ledger)
    return HarnessRun(
        result=result, task_id=task_id, ledger_path=ledger_path, ledger_hash=ledger.last_hash()
    )


def run_plan(
    plan: HarnessPlan,
    *,
    workspace: str | Path = ".",
    ledger_dir: str | Path | None = None,
    task_id: str | None = None,
    permission: PermissionMode = PermissionMode.AUTO_EDIT,
    finalize: bool = True,
    max_steps: int = DEFAULT_MAX_STEPS,
    sink: JsonlSink | None = None,
    model_config: Any = None,
    tool_runtime: Any = None,
) -> HarnessRun:
    """Execute an approved plan.

    With a ``model_config`` the strategy is the real loop, so the steps have an
    actor that can actually call tools.  Without one, the run has a planner but
    nobody to execute — every step would emit an empty thought and be marked
    violated, which is what ``xenon exec --plan`` used to do.
    """

    if not Path(workspace).is_dir():
        # Basic preconditions first: a missing workspace is not an "actor"
        # problem, and reporting it as one would be misleading.
        raise ValueError(f"workspace is not a directory: {workspace}")

    # Two legitimate shapes for a given plan:
    #   * every step is capability-bound -> deterministic follow-plan, no model
    #     per step (the runtime executes the bound tool itself);
    #   * some step is free-form -> the step actor has to decide what to do, so
    #     the profile must not follow the plan blindly and a model is required.
    free_steps = [
        step.id
        for step in plan.proposal.steps
        if getattr(step, "intent", None) is None
    ]
    if model_config is not None and free_steps:
        from dataclasses import replace

        from xenon.harness.llm import build_llm_loop_strategy

        profile = LoopProfile(
            plan=True,
            step_scope=True,
            follow_plan=not free_steps,
        )
        strategy: Any = replace(
            build_llm_loop_strategy(model_config, profile),
            # The plan is *given*: the model's job is to execute its steps,
            # not to invent a different one.
            planner=lambda view: plan.proposal,
        )
    else:
        if free_steps:
            raise ValueError(
                "run_plan requires model_config when steps are not "
                f"capability-bound (free-form steps: {free_steps}); without "
                "an actor they cannot be executed"
            )
        from xenon.kernel.contracts import Finish
        from xenon.kernel.strategies import LoopStrategy

        strategy = LoopStrategy(
            LoopProfile(plan=True, step_scope=True, follow_plan=True),
            actor=lambda view: Finish("completed"),
            fixed_plan=plan.proposal,
        )
    # A human-authored plan already answered "may this command run?": it names
    # the capability and the command.  Without this, a headless plan stops at
    # the first `verify` step (nobody can answer the prompt behind it) and the
    # operator reaches for `--permission bypass`, which authorizes everything.
    #
    # Only in AUTO_EDIT: that mode already means "workspace writes run freely".
    # In READ_ONLY a grant would *upgrade* the mode (grants are consulted before
    # the read-only branch), and in SCOPED asking is the point.  Free-form steps
    # are skipped too — the plan did not say what they run.
    grants: tuple[Any, ...] = ()
    if permission is PermissionMode.AUTO_EDIT:
        from xenon.harness.plan import plan_grants

        grants = plan_grants(plan.proposal, task_id=str(task_id or ""))

    return run_task(
        plan.objective,
        strategy=strategy,
        workspace=workspace,
        ledger_dir=ledger_dir,
        task_id=task_id,
        permission=permission,
        finalize=finalize,
        max_steps=max_steps,
        sink=sink,
        tool_runtime=tool_runtime,
        session_grants=grants,
    )


def result_json(result: TaskResult) -> str:
    return canonical_json(result)


def write_result(result: TaskResult, stream: TextIO) -> None:
    stream.write(result_json(result))
    stream.write("\n")
    stream.flush()


__all__ = [
    "HarnessRun",
    "JsonlSink",
    "ledger_path_for",
    "result_json",
    "resume_task",
    "run_plan",
    "run_task",
    "write_result",
]
