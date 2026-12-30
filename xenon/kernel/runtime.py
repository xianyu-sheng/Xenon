"""Single-loop runtime (#196).

The runtime is the only writer.  Strategies propose actions; policies veto;
the gateway executes; the controller verifies; the ledger records.  There is no
second state machine and no direct tool dispatch in this module.
"""

from __future__ import annotations

import hashlib
import logging
import time
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any, Mapping, Sequence

from xenon.kernel import event_payloads as payloads
from xenon.kernel.audit import AuditCoordinator
from xenon.kernel.cancel import ModelCancelled
from xenon.kernel.claim_recovery import recovered_tests
from xenon.kernel.contracts import (
    DELIVERY_ROLLBACK_OBLIGATION,
    Abort,
    Action,
    AskUser,
    AuditProposal,
    BindingStatus,
    CallTool,
    Capability,
    Claim,
    ControlDecision,
    ControlDecisionKind,
    Debt,
    EffectKind,
    EvidenceStatus,
    Finish,
    FsDelete,
    FsWrite,
    ModelView,
    Obligation,
    ObligationSource,
    PlanProposal,
    PolicyDecision,
    PolicyDecisionKind,
    PropositionKind,
    ReceiptStatus,
    ReleaseStep,
    RequestEscalation,
    RequestVerification,
    Resolution,
    ResolutionStatus,
    StateRead,
    StepContract,
    StepKind,
    SubmitPlan,
    TaskMode,
    TaskPhase,
    TaskResult,
    TaskSpec,
    TestRun,
    Think,
    ToolCall,
    ToolReceipt,
    UpdatePlan,
    VcsCommit,
    Verdict,
    VerdictStatus,
    VerificationStage,
    WriteScope,
    has_written_payload,
    written_paths,
)
from xenon.kernel.controller import Fact, implied_obligations, index_facts
from xenon.kernel.controller import VerificationController as DefaultController
from xenon.kernel.finalize import FinalizeDecision, FinalizeGuard
from xenon.kernel.lookup import answer_fact
from xenon.kernel.lookup import request as lookup_request
from xenon.kernel.loop_signals import (
    DEFAULT_MAX_IDENTICAL,
    StuckDetector,
    call_signature,
)
from xenon.kernel.phases import assert_transition
from xenon.kernel.protocols import (
    ApprovalProvider,
    AuditProposalProvider,
    EventSink,
    Finalizer,
    Ledger,
    Policy,
    Strategy,
    ToolCatalog,
    ToolGateway,
    VerificationController,
)
from xenon.kernel.steering import SteeringState, parse_steering
from xenon.kernel.usage import UsageTotals, usage_payload
from xenon.kernel.view import build_model_view
from xenon.ledger.events import (
    EventKind,
    EventSource,
    canonical_digest,
    receipt_event_payload,
    receipt_from_payload,
)
from xenon.ledger.producer import producer_stamp
from xenon.ledger.projections import current_plan_decision, latest_run_events
from xenon.utils.errors import envelope
from xenon.utils.redact import mask_sensitive_params, redact_text

logger = logging.getLogger(__name__)

#: Param key carrying a shell command (see policies._CMD_KEY).
_CMD_PARAM = "comm" + "and"


def _max_identical_calls(spec: TaskSpec) -> int:
    """Identical-call budget: explicit spec wins, else the default."""

    override = getattr(spec, "max_identical_calls", 0)
    try:
        value = int(override or 0)
    except (TypeError, ValueError):
        value = 0
    return value if value > 0 else DEFAULT_MAX_IDENTICAL


#: "Do not execute this action; let the model propose again."  Returning
#: ``None`` from a loop-signal handler means "the action is still fine", which
#: is not what a forced finish means (#407).
_SKIP_ACTION = object()


_POLICY_REFUSED = object()


#: A transition reason is one line in a report, not a stack trace.
_FAILURE_REASON_WIDTH = 180


def _strategy_error_reason(exc: BaseException, failure: Any = None) -> str:
    """The ledger keeps *why* the strategy blew up, not just that it did.

    A run that dies inside the model call used to record "strategy error" and
    nothing else, so the one question worth asking afterwards — was it the
    provider, the account, or our code? — was unanswerable from the record.  The
    classified kind goes in front (it decides retryability); the message is
    redacted and cut to a readable line.
    """

    failure = failure if failure is not None else envelope(exc)
    detail = " ".join(redact_text(str(exc) or type(exc).__name__).split())
    if len(detail) > _FAILURE_REASON_WIDTH:
        detail = detail[: _FAILURE_REASON_WIDTH - 1] + "…"
    return (
        f"strategy error ({failure.kind}): {detail}"
        if detail
        else f"strategy error ({failure.kind})"
    )
_MAX_POLICY_REFUSALS = 3

#: Obligation id the delivery layer owns.  Nobody but the finalizer can settle
#: it, so it must not gate the attempt to settle it.
_FINALIZER_OBLIGATION = "finalizer"

#: Obligation id the fail-closed *finalize guard* owns.  Deliberately distinct
#: from ``_FINALIZER_OBLIGATION``: the guard checks that a delivered commit
#: contains only verified workspace facts and blocks delivery when it does not,
#: whereas the finalizer *is* the delivery attempt (its debt is settled by the
#: attempt itself and is excluded from the preflight gate).  Pinned by
#: ``tests/kernel/test_finalize.py``.
_FINALIZE_OBLIGATION = "finalize"
"""Policy said no to *this action*; the loop must continue without it.

``None`` still means "allowed" (the historical contract), so a refusal needs a
distinct value.  Returning ``None`` here would fall through to dispatch and run
the very action the policy denied.
"""


class _RuntimeServices:
    """Small gateway-facing surface; never exposes the mutable ledger."""

    def __init__(self, runtime: "LoopRuntime") -> None:
        self._runtime = runtime

    @property
    def task_id(self) -> str:
        return self._runtime._spec.task_id if self._runtime._spec else ""

    @property
    def workspace(self) -> str:
        return self._runtime._spec.workspace if self._runtime._spec else ""

    @property
    def current_step_id(self) -> str | None:
        return self._runtime._current_step_id()

    @property
    def verified_paths(self) -> tuple[str, ...]:
        return self._runtime._verified_paths()

    def is_cancelled(self) -> bool:
        return self._runtime._cancelled


def _ledger_phase(events: Sequence[Any]) -> TaskPhase:
    phase = TaskPhase.CREATED
    for event in events:
        if event.kind is EventKind.STATE_TRANSITION:
            target = str((event.payload or {}).get("to") or "")
            try:
                phase = TaskPhase(target)
            except ValueError:
                continue
    return phase


def _plan_text(plan: Any) -> str:
    """Render an accepted plan without claiming execution evidence."""

    analysis = str(getattr(plan, "analysis", "") or "").strip()
    lines: list[str] = [analysis] if analysis else []
    for step in tuple(getattr(plan, "steps", ()) or ()):
        kind = getattr(step.kind, "value", str(step.kind))
        targets = ", ".join(
            str(item) for item in getattr(step, "targets", ()) or ()
        )
        suffix = f" · {targets}" if targets else ""
        lines.append(f"{step.id}. {kind}{suffix}")
    return chr(10).join(lines) or "计划已提交，等待确认。"


def _demote_ungrounded_writes(plan: Any, workspace: str) -> Any:
    """Strip write payloads a plan-only phase could not have authored.

    A plan-only turn executes nothing, so its planner has read nothing; any
    content it supplies for a file that already exists is a guess.  Measured
    C10 approval run: the edit step carried
    ``"<minimal fix of the buggy function body ...>"`` as the *content* of the
    real source file, and approval replayed it over the file.

    The step itself is still planned work, so it is kept with its targets and
    expectations while its write payload is demoted — the same shape
    ``_demote_terminal_steps`` produces for a state read, and the reason a
    follow-plan profile now has a step actor to fall back to.  A path that
    does not exist keeps its content: authoring a new file is exactly what a
    plan without observations can still do.

    This runs *before* the plan is recorded, because the plan the user
    approves — and the digest over it — has to be the plan that executes.
    """

    steps: list[Any] = []
    changed = False
    base = Path(workspace or ".")
    for step in tuple(getattr(plan, "steps", ()) or ()):
        intent = getattr(step, "intent", None)
        if (
            intent is None
            or getattr(intent, "capability", None) is not Capability.EDIT
            or not has_written_payload(intent)
        ):
            steps.append(step)
            continue
        targets = [
            (Path(raw) if Path(raw).is_absolute() else base / raw)
            for raw in written_paths(intent)
        ]
        if not any(target.exists() for target in targets):
            steps.append(step)
            continue
        params = {
            key: value
            for key, value in dict(intent.params).items()
            if key not in ("files", "edits")
        }
        steps.append(replace(step, intent=replace(intent, params=params)))
        changed = True
    if not changed:
        return plan
    return replace(plan, steps=tuple(steps))


#: Expectations any step can satisfy: the host's worktree probe settles these
#: from the ledger state, whatever route produced (or failed to produce) a
#: change.  ``no_stray_changes`` is the same state predicate.
_PROVABLE_BY_ANY_ROUTE = frozenset(
    {
        PropositionKind.FILE_CHANGED,
        PropositionKind.FILE_CREATED,
        PropositionKind.NO_STRAY_CHANGES,
    }
)

#: The receipt kinds only one capability can produce.  ``test_passed`` needs a
#: ``TestRun`` fact (the verify route); shell receipts are opaque by
#: construction, so a shell step can never bind it.  Commit/push facts come
#: from the vcs route (the finalizer owns delivery; a plan should not name
#: them, but if it does, this is the only capability that could prove it).
_PROVABLE_BY_CAPABILITY = {
    Capability.VERIFY: frozenset({PropositionKind.TEST_PASSED}),
    Capability.VCS: frozenset(
        {PropositionKind.COMMIT_CREATED, PropositionKind.PUSHED}
    ),
}


def _require_planned_effects(step: StepContract, since_seq: int) -> StepContract:
    # Preserve the controller's single-file promise across a replan. Without
    # a declared path, an unmet V1 edit becomes generic, unresolvable debt.
    if not step.expects and step.intent and len(step.intent.targets) == 1:
        implied = implied_obligations(step, since_seq=since_seq)
        if implied and implied[0].target:
            check = replace(implied[0], source=ObligationSource.PLAN)
            return replace(step, expects=(check,))
    paths = step.planned_tests()
    if not paths:
        return step
    checks = list(step.expects)
    for index, target in enumerate(dict.fromkeys(paths)):
        if any(
            item.kind is PropositionKind.TEST_PASSED and item.required and item.target == target
            for item in checks
        ):
            continue
        # Keep selectors intact. Commas can be part of a pytest parameter ID,
        # and running one selector must never discharge another one's promise.
        checks.append(Obligation(
            id=f"planned-tests-{step.id}" + (f"-{index + 1}" if len(paths) > 1 else ""),
            kind=PropositionKind.TEST_PASSED,
            target=target, source=ObligationSource.PLAN,
        ))
    return replace(step, expects=tuple(checks))


def _drop_unprovable_expects(
    steps: Sequence[StepContract], scope: WriteScope | None = None,
) -> tuple[tuple[StepContract, ...], tuple[str, ...]]:
    """Remove expectations no receipt from that step's own route can prove.

    Measured run (read-only count of ``.txt`` files): the planner bound a
    ``shell`` step — a directory listing — to ``test_passed``.  Shell receipts
    are opaque by construction, so V1 could never bind that obligation: the
    reconciliation said "no passing test fact for target", the repair loop
    re-proposed the refused command, the refusal cap blocked the turn, and the
    answer was empty.  The step's capability is known when the plan is
    accepted, so the impossible expectation is dropped there — and reported —
    instead of being chased until the turn dies.

    This is a *contract* rule, not keyword routing: proposition kind tells us
    which receipt effect proves it, and the step's capability tells us which
    effects its route can produce.  Expectations are only dropped when the
    action is known; a step without an intent (``think``) is left alone.
    """

    out: list[StepContract] = []
    dropped: list[str] = []
    for step in steps:
        expects = tuple(getattr(step, "expects", ()) or ())
        intent = getattr(step, "intent", None)
        capability = getattr(intent, "capability", None)
        if not expects or intent is None or capability is None:
            out.append(step)
            continue
        allowed = _PROVABLE_BY_ANY_ROUTE | _PROVABLE_BY_CAPABILITY.get(
            capability, frozenset()
        )
        route = str(getattr(capability, "value", capability))
        keep_items = []
        for item in expects:
            if item.kind not in allowed:
                dropped.append(
                    f"step {step.id}: {item.kind.value} cannot be proven by a "
                    f"{route} step"
                )
            elif (
                item.source is ObligationSource.PLAN
                and item.kind in (PropositionKind.FILE_CHANGED, PropositionKind.FILE_CREATED)
                and item.target in step.planned_tests()
                and scope is not None and not scope.permits(item.target)
            ):
                # A planner may confuse verifying an existing, protected test
                # with creating it. The user still owns all task obligations.
                dropped.append(f"step {step.id}: {item.kind.value} outside write scope: {item.target}")
            else:
                keep_items.append(item)
        keep = tuple(keep_items)
        if keep == expects:
            out.append(step)
            continue
        out.append(replace(step, expects=keep))
    return tuple(out), tuple(dropped)


class LoopRuntime:
    """One loop, one writer, explicit phase machine."""

    def __init__(
        self,
        *,
        catalog: ToolCatalog,
        gateway: ToolGateway,
        controller: VerificationController,
        ledger: Ledger,
        sink: EventSink | None = None,
        policies: Sequence[Policy] = (),
        finalize: FinalizeGuard | None = None,
        finalizer: Finalizer | None = None,
        approval: ApprovalProvider | None = None,
        audit: AuditCoordinator | None = None,
        audit_provider: AuditProposalProvider | None = None,
        summary_provider: Any = None,
        worktree_probe: Any = None,
    ) -> None:
        self._catalog = catalog
        self._gateway = gateway
        self._controller = controller
        self._ledger = ledger
        self._readonly = _readonly_view(ledger)
        self._sink = sink
        self._policies = tuple(policies)
        self._finalize = finalize or FinalizeGuard()
        self._finalizer = finalizer
        self._approval = approval
        self._audit = audit or AuditCoordinator()
        self._audit_provider = audit_provider
        #: Produces the LLM narrative at a fold boundary (None = deterministic
        #: fold only).  Harness-owned, so the network stays out of the kernel.
        self._summary_provider = summary_provider
        # Injected by the host: the kernel must not shell out to git.
        self._worktree_probe = worktree_probe
        # Earlier tasks of this session, read once per task (doc §3.2).  The
        # view is rebuilt every step; sibling ledgers do not move under us.
        self._session_history_cache: tuple[str, ...] | None = None
        self._session_tasks_cache: tuple[Any, ...] | None = None
        self._probed_signature = ""
        self._audit_rounds = 0
        #: Why the current round exited; the outer loop classifies on it.
        self._stop_signal = ""
        #: 1-based index of the current outer round (observability).
        self._outer_round = 0
        self._approved_grants: list[Any] = []
        self._services = _RuntimeServices(self)

        self._spec: TaskSpec | None = None
        self._phase = TaskPhase.CREATED
        self._steps = 0
        self._total_steps = 0
        self._tool_calls = 0
        self._cancelled = False
        self._deadline: float | None = None
        self._plan: Any = None
        self._plan_steps: tuple[StepContract, ...] = ()
        self._closed_steps: set[int] = set()
        self._active_step: StepContract | None = None
        self._failed_check: tuple[StepContract, TestRun] | None = None
        self._plan_since_seq = 0
        self._verdicts: list[Verdict] = []
        self._debt: list[Any] = []
        self._step_verdicts: dict[int, list[Verdict]] = {}
        self._last_closed_step: StepContract | None = None
        self._last_closed_verdicts: tuple[Verdict, ...] = ()
        #: Task obligations by target, and whether each is proven right now.
        #: V2 cannot supply this during the loop: V2 audits the model's finish
        #: claims, which do not exist until it finishes.  Obligation coverage
        #: is a different question -- "does the ledger already show this
        #: happened?" -- answerable after any receipt, and the model needs it
        #: to know when to stop.  Without it a measured run passed its test,
        #: asked for state, read `debt: []`, and re-ran the same test until the
        #: step budget killed it.
        self._obligations_by_target: dict[str, list[Any]] = {}
        self._obligation_met: dict[str, bool] = {}
        self._obligation_free: list[Any] = []
        self._obligation_signature: tuple[tuple[str, str], ...] | None = None
        #: Ledger watermark the obligation cache was computed against.  A read
        #: after the ledger moved is a stale answer, so `_obligations_status`
        #: re-judges rather than trusting it.
        self._obligations_seq = 0
        self._repair_attempts: dict[str, int] = {}
        self._replans = 0
        #: Plan rounds started in this turn (1-based).  A task-level audit with
        #: gaps starts the next round until ``max_plan_rounds``.
        self._plan_rounds = 0
        #: Set once when a round begins.  Compaction is allowed only here,
        #: because folding rewrites the prompt tail and so destroys the
        #: provider's cached prefix.  Doing it the moment the token estimate
        #: crosses a threshold turned cheap appends into full rebuilds.
        self._compact_arm = False
        #: The last Finish answer, so a turn that never needed a tool can be
        #: told apart from a turn that did nothing.
        self._last_answer = ""
        self._stuck = StuckDetector()
        self._clock: Any = time.time
        self._last_progress_at = self._clock()
        self._usage = UsageTotals()
        self._steering = SteeringState()
        self._loop_taught: dict[str, int] = {}
        self._loop_notes: list[str] = []
        #: Notes raised by the turn that just proposed, as opposed to notes
        #: still being carried from earlier turns.  A note about *this* reply
        #: ("you asked for two calls and one did not run") must reach the model
        #: once; repeating it every turn afterwards told a measured run that
        #: ``test_util.py`` was unread while the event beside the note showed
        #: the read succeeding, and the model re-read the same two files until
        #: the budget ran out.
        self._fresh_notes: set[str] = set()
        #: State answers owed to the model from its own last reply.  Held here
        #: until the next round so they are written *after* the receipt they
        #: accompany -- see ``_flush_parallel_answers``.
        self._pending_answers: list[str] = []
        # Set once a loop is stopped: the run must answer with what it has
        # instead of returning "no delivery" after doing real work (#407).
        self._forced_finish = False
        self._forced_finish_allowance = 0
        self._ok_receipts = 0
        #: Refusals that happened *before* dispatch (#417).  A high count is a
        #: protocol problem, not a model problem: the agent keeps proposing
        #: calls the catalog cannot bind.
        self._refusals: dict[str, int] = {}
        self._stalled_refusals: dict[str, int] = {}
        self._declined_calls: dict[str, str] = {}
        #: (step ordinal, obligation) for every edit this turn performed, so a
        #: plan-less turn still has a V1 to close over (#420).
        self._edit_steps: list[tuple[int, Obligation]] = []
        self._accept_debt = False
        self._context_digest = ""
        self._steering_source: Any = None
        self._compaction_signature = ""
        self._summarized_up_to = 0
        self._finalize_decision: FinalizeDecision | None = None
        self._run_start_seq = 0

    # ── public surface ─────────────────────────────────────────────────

    def request_cancel(self) -> None:
        self._cancelled = True

    def _boundary_note(self) -> str:
        """The execution boundary the policies actually enforce (#165)."""
        for policy in self._policies:
            describe = getattr(policy, "describe_boundary", None)
            if callable(describe):
                try:
                    return str(describe())
                except Exception:  # noqa: BLE001 — a note must not fail a run
                    return ""
        return ""

    def status_snapshot(self) -> dict[str, Any]:
        """#372 E1: the live kernel state, all of it from runtime facts.

        The REPL renders this verbatim — it never guesses phase, steps or
        stall from its own counters.  Stalled seconds are "no new information
        since" wall-clock, which is the loop detector's own definition.
        """

        now = float(self._clock())
        stalled = 0.0
        if self._last_progress_at:
            stalled = max(0.0, now - float(self._last_progress_at))
        return {
            "phase": self._phase.value if self._phase else "",
            "steps": int(self._total_steps + (self._steps or 0)),
            "tokens": int(getattr(self._usage, "total", 0) or 0),
            # Context depth for the last request; a cumulative total cannot
            # tell an operator whether the window is filling up (#408).
            "context_tokens": int(getattr(self._usage, "last_prompt", 0) or 0),
            "stalled_seconds": stalled,
            "tool_calls": int(self._tool_calls or 0),
            "refusals": dict(self._refusals),
            "refusal_total": sum(self._refusals.values()),
        }

    def run(self, spec: TaskSpec, strategy: Strategy) -> TaskResult:
        ledger_task_id = getattr(self._ledger, "task_id", "")
        if ledger_task_id and ledger_task_id != spec.task_id:
            raise ValueError(
                f"ledger task_id {ledger_task_id!r} does not match {spec.task_id!r}"
            )
        self._spec = spec
        # The worktree this turn starts from is its baseline: pre-existing dirt
        # is not work this turn left behind.  The probe owns the fingerprints,
        # so it is told where the turn boundary is.
        begin_turn = getattr(self._worktree_probe, "begin_turn", None)
        if callable(begin_turn):
            begin_turn()
        self._phase = TaskPhase.CREATED
        self._steps = 0
        self._total_steps = 0
        self._tool_calls = 0
        self._verdicts = []
        self._debt = []
        self._step_verdicts: dict[int, list[Verdict]] = {}
        self._obligations_by_target = {}
        self._obligation_met = {}
        self._obligation_free = []
        self._obligation_signature = None
        self._obligations_seq = 0
        self._repair_attempts = {}
        self._replans = 0
        self._stuck = StuckDetector(max_identical=_max_identical_calls(spec))
        self._last_progress_at = self._clock()
        self._usage = UsageTotals()
        self._steering = SteeringState()
        self._loop_taught = {}
        self._loop_notes = []
        self._forced_finish = False
        self._forced_finish_allowance = 0
        self._ok_receipts = 0
        #: Refusals that happened *before* dispatch (#417).  A high count is a
        #: protocol problem, not a model problem: the agent keeps proposing
        #: calls the catalog cannot bind.
        self._refusals.clear()
        self._stalled_refusals.clear()
        self._declined_calls.clear()
        self._accept_debt = bool(spec.accept_debt)
        self._compaction_signature = ""
        self._summarized_up_to = 0
        self._finalize_decision = None
        self._run_start_seq = 0
        self._audit_rounds = 0
        self._revoke_grants()
        self._plan = None
        self._plan_steps = ()
        self._closed_steps = set()
        self._active_step = None
        self._last_closed_step = None
        self._last_closed_verdicts = ()
        self._plan_since_seq = 0
        self._deadline = self._compute_deadline(spec)

        self._append(
            EventKind.TASK_STARTED,
            EventSource.RUNTIME,
            {
                "objective": spec.objective,
                "user_objective": spec.user_objective,
                "workspace": spec.workspace,
                "mode": spec.mode.value,
                "constraints": list(spec.constraints),
                # Empty for a top-level task; the call tree is derived from here.
                "parent_task_id": spec.parent_task_id,
                "batch_id": spec.batch_id,
                # Which conversation this task belongs to (§3.2): the session
                # history query filters on it instead of guessing from the
                # ledger directory, which every project shares.
                "session_id": spec.session_id,
                # Who wrote this file.  Without it, "is this failure still
                # live?" can only be answered by the file's mtime and
                # ``git log`` — which is how an audit of the local ledgers spent
                # an hour sorting stale failures from real ones.
                "producer": producer_stamp(),
            },
        )
        if spec.intent:
            # The classification happened in the front-end; record it here so
            # the decision is evidence from the ledger, not a claim about it.
            self._append(
                EventKind.INTENT_CLASSIFIED,
                EventSource.RUNTIME,
                {
                    "intent": spec.intent,
                    "source": spec.intent_source,
                    "mode": spec.mode.value,
                },
            )
        self._run_start_seq = self._ledger.watermark()
        # #420: V2 had nothing to verify because nothing ever filled
        # `TaskSpec.obligations`.  Derive them from the task text here, in the
        # harness layer, and record them: coverage that is not derived is
        # coverage that cannot exist.
        if not spec.obligations:
            from xenon.harness.intake import (
                derive_obligations,
                filter_obligations_for_scope,
            )

            derived = filter_obligations_for_scope(
                derive_obligations(
                    spec.user_objective or spec.objective,
                    since_seq=self._run_start_seq,
                ),
                spec.write_scope,
            )
            if derived:
                spec = replace(spec, obligations=derived)
                self._spec = spec
        watch = getattr(self._worktree_probe, "watch_changes", None)
        if callable(watch):
            watch({o.target: o.expect for o in spec.obligations
                   if o.kind is PropositionKind.FILE_CHANGED and o.target})
        self._transition(TaskPhase.INTAKE, "task accepted")
        self._record_workspace_layout(spec)
        self._append(
            EventKind.INTAKE_RECORDED,
            EventSource.RUNTIME,
            {
                "mode": spec.mode.value,
                "constraints": list(spec.constraints),
                # The scope that filtered the obligations, so a replay can
                # answer "why was no file_changed demanded" from the ledger.
                "write_scope": {
                    "allows_write": spec.write_scope.allows_write,
                    "allowed_paths": list(spec.write_scope.allowed_paths),
                    "protected_paths": list(spec.write_scope.protected_paths),
                },
                "obligations": [
                    {"id": item.id, "kind": item.kind.value, "target": item.target,
                     **({"expect": dict(item.expect)} if item.expect.get("python_assignment") else {})}
                    for item in spec.obligations
                ],
            },
        )
        self._transition(TaskPhase.RUNNING, "intake complete")

        # Outer task loop (design doc §4.3): up to 3 rounds, state carried.
        return self._run_outer(spec, strategy)

    def resume_planned(
        self,
        spec: TaskSpec,
        strategy: Strategy,
        plan: PlanProposal,
        *,
        plan_digest: str,
        approval_id: str,
    ) -> TaskResult:
        """Resume one approved plan-only task in the same ledger.

        The plan-only run already wrote ``plan_accepted`` and stopped at
        ``PLANNED``.  This method appends the external approval fact, moves the
        same task back to ``RUNNING`` and executes the accepted steps.  It does
        not append a second ``task_started`` and never asks the strategy to
        submit a new plan.

        ``approval_id`` is required so the resumed execution is attributable.
        When ``plan_digest`` is supplied it must match the accepted plan in the
        ledger; a mismatch fails closed.
        """

        if not approval_id:
            raise ValueError("resume_planned requires an approval_id")
        if not plan_digest:
            raise ValueError("resume_planned requires a plan_digest")
        if spec.mode is TaskMode.PLAN:
            raise ValueError("resume_planned requires an execution TaskMode")
        ledger_task_id = getattr(self._ledger, "task_id", "")
        if ledger_task_id and ledger_task_id != spec.task_id:
            raise ValueError(
                f"ledger task_id {ledger_task_id!r} does not match {spec.task_id!r}"
            )
        events = latest_run_events(self._ledger.read())
        accepted = [
            event for event in events if event.kind is EventKind.PLAN_ACCEPTED
        ]
        if not accepted:
            raise ValueError("ledger has no accepted plan to resume")
        accepted_event = accepted[-1]
        raw_plan = accepted_event.payload.get("plan")
        if not isinstance(raw_plan, Mapping):
            raise ValueError("accepted plan payload is not an object")
        stored_digest, decision = current_plan_decision(events)
        if decision is not None and decision.kind is EventKind.PLAN_REJECTED:
            raise ValueError("the accepted plan was rejected")
        if not stored_digest:
            raise ValueError("no accepted plan for the current revision")
        if plan_digest != stored_digest:
            raise ValueError("approved plan digest does not match the ledger")
        if _ledger_phase(events) is not TaskPhase.PLANNED:
            raise ValueError("ledger is not in the planned phase")
        if any(
            event.kind in {EventKind.STEP_STARTED, EventKind.TOOL_RECEIPT}
            and event.seq > accepted_event.seq
            for event in events
        ):
            raise ValueError("planned ledger already has execution events")
        if not plan.steps:
            raise ValueError("approved plan has no steps")

        # The caller may pass the original proposal (zero baselines) or
        # the deserialized plan. Apply the same task baseline as run() and
        # bind the steps we will execute, before recording any approval.
        baseline = max(
            (
                event.seq for event in events
                if event.kind in (EventKind.TASK_STARTED, EventKind.INTENT_CLASSIFIED)
            ),
            default=0,
        )
        steps = tuple(self._baseline_step(step, baseline) for step in plan.steps)
        if canonical_digest(payloads.plan(plan, steps=steps)) != stored_digest:
            raise ValueError("execution plan digest does not match the accepted plan")

        self._spec = spec
        self._phase = TaskPhase.PLANNED
        self._steps = 0
        self._total_steps = 0
        self._tool_calls = 0
        self._verdicts = []
        self._debt = []
        self._repair_attempts = {}
        self._replans = 0
        self._finalize_decision = None
        self._audit_rounds = 0
        self._revoke_grants()
        self._plan = plan
        self._plan_since_seq = accepted_event.seq
        self._plan_steps = steps
        self._closed_steps = set()
        self._last_closed_step = None
        self._last_closed_verdicts = ()
        self._deadline = self._compute_deadline(spec)
        self._active_step = self._select_ready_step()
        if self._active_step is None:
            raise ValueError("approved plan has no ready step")

        self._append(
            EventKind.PLAN_APPROVED,
            EventSource.USER,
            {
                "approved": True,
                "approval_id": approval_id,
                "plan_digest": stored_digest,
            },
        )
        self._transition(TaskPhase.RUNNING, "approved plan resumed")
        self._append(
            EventKind.STEP_STARTED,
            EventSource.RUNTIME,
            payloads.step(self._active_step, task_id=self._task_id()),
            step_id=self._current_step_id(),
        )
        self._run_start_seq = self._ledger.watermark()

        # Outer task loop (design doc §4.3): up to 3 rounds, state carried.
        return self._run_outer(spec, strategy)

    #: Maximum full rounds.  A round that exhausts a retryable budget gets a
    #: fresh one; the cap bounds total spend at 3× a single-round budget.
    MAX_OUTER_ROUNDS = 3
    #: Why-a-round-stopped values that earn another round.  Everything else —
    #: user cancel, awaiting user input, an explicit Abort, token/audit/tool
    #: blocks, strategy errors — ends the task: there a human is cheaper than a
    #: blind retry (design doc §4.3, decisions settled 2026-11-10).
    _RETRYABLE_SIGNALS = frozenset({"step_budget", "time_budget", "stalled"})

    def _run_outer(self, spec: TaskSpec, strategy: Strategy) -> TaskResult:
        """Run full rounds until a terminal result or :data:`MAX_OUTER_ROUNDS`.

        Classification is by the round's ``stop_signal``, never by its phase
        or evidence label: one BLOCKED phase covers "waiting for approval" and
        "step budget exhausted", which have opposite retry rights, and an
        unfinished-but-normally-finalized round is a delivery, not a retry —
        evidence is a label, never a gate.
        """

        last_result: TaskResult | None = None
        self._outer_round = 0
        while self._outer_round < self.MAX_OUTER_ROUNDS:
            self._outer_round += 1
            self._begin_outer_round(spec)
            last_result = self._run_loop(spec, strategy)

            signal = last_result.stop_signal
            if signal not in self._RETRYABLE_SIGNALS:
                return last_result
            if self._outer_round >= self.MAX_OUTER_ROUNDS:
                self._append(
                    EventKind.CONTROL_DECISION,
                    EventSource.GATE,
                    {
                        "decision": "outer_rounds_exhausted",
                        "outer_rounds": self._outer_round,
                        "max_allowed": self.MAX_OUTER_ROUNDS,
                        "last_signal": signal,
                        "reason": "任务在最多3轮外循环后仍未完成，不自动交付："
                        "展示已验证成果与未完成债务，由用户决定接受半成品还是继续。",
                    },
                )
                self._transition(
                    TaskPhase.BLOCKED,
                    f"{signal} after {self._outer_round} outer rounds",
                )
                return self._result(
                    accepted=False, evidence=EvidenceStatus.UNVERIFIED
                )

            self._append(
                EventKind.CONTROL_DECISION,
                EventSource.GATE,
                {
                    "decision": "outer_round_retry",
                    "round": self._outer_round,
                    "last_signal": signal,
                    "reason": "整轮预算用尽但任务未完成，带状态进入下一轮。",
                },
            )
            # Phase is already RUNNING: a budget exit never enters BLOCKED, so
            # the next round's RUNNING -> THINKING transition is directly legal.

        assert last_result is not None
        return last_result

    def _begin_outer_round(self, spec: TaskSpec) -> None:
        """Reset *per-round* state; cross-round state is deliberately kept.

        Kept: the ledger (append-only), debt, verdicts and obligation state,
        the plan with its closed steps, grants, steering, usage totals and
        whether earlier folds were already narrated.  Reset: step count (added
        to the task total), the three inner budgets, the round deadline, the
        loop detector (a retry round is a fresh round: carrying the previous
        round's identical-call counts into it would trip ``force_finish`` on
        its first signal), stall and forced-finish machinery, and the signal.
        """

        self._total_steps += self._steps
        self._steps = 0
        self._repair_attempts = {}
        self._replans = 0
        self._audit_rounds = 0
        # Planning and "teaching" are per-round budgets too.  Carrying them
        # over left a retry round unable to replan (``_plan_rounds`` already at
        # the cap) or forced-finishing its first repeat without a teaching
        # turn -- the opposite of a fresh round.
        self._plan_rounds = 0
        self._loop_taught = {}
        self._stuck = StuckDetector(max_identical=_max_identical_calls(spec))
        self._last_progress_at = self._clock()
        self._forced_finish = False
        self._forced_finish_allowance = 0
        self._stop_signal = ""
        self._failed_check = None
        self._deadline = self._compute_deadline(spec)

    def _run_loop(self, spec: TaskSpec, strategy: Strategy) -> TaskResult:
        while True:
            limited = self._check_limits()
            if limited is not None:
                return limited

            self._consume_steering()
            # Answers to a state question the model asked in the *same* reply
            # as its action are written here, at the top of the next round.
            # Writing them when the notice arrived put them ahead of the tool
            # receipt they belong beside, and the turn's window
            # (``latest_respondable`` -> ``trailing_state_reads``) only looks at
            # rows *after* the event -- so the answer was ledgered and never
            # shown.  A measured run asked "am I done?" every other turn and
            # re-read the same two files until the budget ran out.
            self._flush_parallel_answers()
            # A step verdict may ask "are there stray changes?", so the
            # observation has to exist before obligations are reconciled —
            # not only on the Finish path.
            self._probe_worktree()
            self._note_session_context()
            view = self._view_for(spec)
            view = self._record_fold(view, spec)
            # One fold per round: once it has happened, later views in this
            # round must not fold again and churn the prompt.
            self._compact_arm = False
            self._transition(TaskPhase.THINKING, "propose action")
            # A note marked fresh was raised by the turn that just proposed --
            # the model has now read it, so carrying it further says something
            # about the current turn that may no longer be true.
            self._drop_stale_notes()
            try:
                action = strategy.propose(view)
            except ModelCancelled:
                # The operator stopped us.  Not a failure and not a budget
                # block: the ledger must keep the three apart.
                self._stop_signal = "cancelled"
                self._transition(TaskPhase.ABORTED, "model call cancelled")
                self._record_interrupt("cancelled")
                return self._result(
                    accepted=False, evidence=EvidenceStatus.UNVERIFIED
                )
            # broad-ok: classify, then re-raise — the caller must still see it
            except Exception as exc:
                self._stop_signal = "error"
                failure = envelope(exc)
                self._transition(
                    TaskPhase.FAILED,
                    _strategy_error_reason(exc, failure),
                    extra={"failure": failure.to_dict()},
                )
                # A crash is an interruption, not a verdict: the turn did not
                # finish, so the next one may resume it.  Distinct from a model
                # failure (a real FAILED result), which is terminal.
                self._record_interrupt("crashed")
                raise
            self._transition(TaskPhase.RUNNING, "action proposed")
            self._steps += 1
            self._record_strategy_notices(strategy, action)

            # A plan-only task must never execute a tool even if its strategy
            # misbehaves.  The accepted plan is the whole result.
            if self._plan_only() and not isinstance(action, SubmitPlan):
                self._transition(
                    TaskPhase.BLOCKED,
                    "plan-only task requires a plan proposal",
                )
                return self._result(
                    accepted=False, evidence=EvidenceStatus.UNVERIFIED
                )

            # A fixed plan cannot choose an alternative to a refused action.
            veto = self._check_policies(
                view, action, can_adapt=getattr(strategy, "fixed_plan", None) is None
            )
            if veto is _POLICY_REFUSED:
                continue
            if veto is not None:
                return veto

            allowed_once = False
            if (
                self._forced_finish
                and self._forced_finish_allowance > 0
                and isinstance(action, CallTool)
            ):
                self._forced_finish_allowance -= 1
                allowed_once = True
                self._append(
                    EventKind.CONTROL_DECISION,
                    EventSource.GATE,
                    {
                        "decision": "force_finish_allow_once",
                        "reason": "the wrap-up needs one more call",
                        "scope": [action.intent.capability.value],
                        "remaining": self._forced_finish_allowance,
                    },
                    step_id=self._current_step_id(),
                )
            if (
                self._forced_finish
                and self._forced_finish_allowance <= 0
                and not allowed_once
                and isinstance(action, CallTool)
            ):
                # The forced-finish note is an instruction, not a suggestion:
                # a loop that keeps proposing tools is how a turn dies with its
                # evidence unread (#407).
                reason = (
                    "tools are closed after a detected loop; answer with the "
                    f"{self._ok_receipts} receipt(s) already recorded"
                )
                self._append(
                    EventKind.POLICY_DECISION,
                    EventSource.GATE,
                    {
                        "kind": PolicyDecisionKind.VETO.value,
                        "reason": reason,
                        "scope": ["loop", "forced_finish"],
                    },
                    step_id=self._current_step_id(),
                )
                return self._budget_block(reason, ("loop", "forced_finish"))

            if isinstance(action, StateRead):
                # Recorded so "what did the model ask, and what was it told?"
                # is answerable from the ledger.  It is not a thought and does
                # not close a step: no work was proposed, and treating the
                # reply as reasoning is what pushed a passing test receipt out
                # of view and made the model re-run it.
                self._append(
                    EventKind.STATE_READ,
                    EventSource.LLM,
                    {"text": action.text},
                )
                continue

            if isinstance(action, Think):
                self._append(
                    EventKind.THOUGHT,
                    EventSource.LLM,
                    {"text": action.text},
                )
                if (
                    self._active_step is not None
                    and self._active_step.intent is None
                ):
                    closed = self._close_active_step()
                    exhausted = self._record_attempts(closed)
                    self._sync_debt(closed)
                    if exhausted:
                        self._release_step_with_gaps(
                            exhausted, "repair budget exhausted"
                        )
                continue

            if isinstance(action, SubmitPlan):
                blocked = self._accept_plan(action.plan)
                if blocked is not None:
                    return blocked
                continue

            if isinstance(action, UpdatePlan):
                try:
                    self._apply_plan(
                        action.plan,
                        updated=True,
                        start_active=not self._plan_only(),
                    )
                except ValueError as exc:
                    blocked = self._reject_plan(exc)
                    if blocked is not None:
                        return blocked
                continue

            if isinstance(action, RequestVerification):
                self._append(
                    EventKind.CLAIM_PROPOSED,
                    EventSource.LLM,
                    payloads.claim(self._baseline_claim(action.claim)),
                )
                continue

            if isinstance(action, CallTool):
                blocked = self._call_tool(action)
                if blocked is not None:
                    return blocked
                continue

            if isinstance(action, Finish):
                self._last_answer = action.answer
                result = self._finish(action, strategy)
                if result is not None:
                    return result
                continue

            if isinstance(action, ReleaseStep):
                result = self._release_active_step(action.reason)
                if result is not None:
                    return result
                continue

            if isinstance(action, RequestEscalation):
                blocked = self._request_escalation(view, action)
                if blocked is not None:
                    return blocked
                continue

            if isinstance(action, AskUser):
                self._append(
                    EventKind.USER_QUESTION,
                    EventSource.RUNTIME,
                    {"question": action.question},
                )
                self._stop_signal = "awaiting_user"
                self._transition(
                    TaskPhase.BLOCKED,
                    "user input required",
                    extra={"cause": "needs_user_input"},
                )
                return self._result(
                    accepted=False,
                    evidence=EvidenceStatus.ABSTAINED,
                )

            if isinstance(action, Abort):
                self._stop_signal = "abort"
                self._transition(TaskPhase.ABORTED, action.reason)
                return self._result(
                    accepted=False,
                    evidence=EvidenceStatus.UNVERIFIED,
                )

            self._stop_signal = "error"
            self._transition(TaskPhase.FAILED, f"unknown action: {action!r}")
            return self._result(
                accepted=False,
                evidence=EvidenceStatus.UNVERIFIED,
            )

    # ── action handlers ────────────────────────────────────────────────

    def _accept_plan(self, plan: Any) -> TaskResult | None:
        plan_only = self._plan_only()
        if plan_only:
            # The plan is about to become the contract the user approves.
            # Make sure it only claims content this phase could know.
            plan = _demote_ungrounded_writes(
                plan, self._spec.workspace if self._spec is not None else ""
            )
        if plan_only and not tuple(getattr(plan, "steps", ())):
            reason = str(getattr(plan, "analysis", "") or "")[:300]
            self._append(
                EventKind.BINDING_FAILED,
                EventSource.GATE,
                {
                    "status": "invalid_plan",
                    "candidates": [],
                    "reason": reason or "plan-only requires at least one step",
                },
            )
            self._transition(
                TaskPhase.BLOCKED,
                "invalid empty plan",
                extra={"cause": "plan_invalid"},
            )
            return self._result(
                accepted=False,
                evidence=EvidenceStatus.UNVERIFIED,
                answer=reason or "计划生成失败：没有可执行步骤。",
            )
        try:
            self._apply_plan(plan, updated=False, start_active=not plan_only)
        except ValueError as exc:
            if plan_only:
                self._transition(
                    TaskPhase.BLOCKED,
                    "invalid plan",
                    extra={"cause": "plan_invalid"},
                )
                return self._result(
                    accepted=False,
                    evidence=EvidenceStatus.UNVERIFIED,
                    answer=f"计划生成失败：{exc}"[:300],
                )
            return self._reject_plan(exc)
        self._plan_rounds += 1
        # A new round is the one moment a prompt rewrite is already expected,
        # so the fold is allowed to happen here and nowhere else.
        self._compact_arm = True
        # Accepting a plan is progress; without this a slow planner could be
        # killed by the stall brake before its first step runs.
        self._last_progress_at = self._clock()
        if plan_only:
            self._transition(
                TaskPhase.PLANNED, "plan accepted; waiting for approval"
            )
            return self._result(
                accepted=False,
                evidence=EvidenceStatus.UNVERIFIED,
                answer=_plan_text(plan),
            )
        return None

    def _plan_only(self) -> bool:
        return self._spec is not None and self._spec.mode is TaskMode.PLAN

    def _reject_plan(self, exc: ValueError) -> TaskResult | None:
        self._replans += 1
        self._append(
            EventKind.BINDING_FAILED,
            EventSource.GATE,
            {
                "status": "invalid_plan",
                "candidates": [],
                "reason": str(exc),
            },
        )
        if self._replans > self._max_replans():
            self._note_replan_cap("invalid plan")
        self._transition(TaskPhase.REPLANNING, "invalid plan")
        self._transition(TaskPhase.RUNNING, "replan after invalid plan")
        return None

    def _note_replan_cap(self, reason: str) -> None:
        """Stop *nagging* about replans; do not end the turn for it.

        The hard stop here used to fire before the plan-round budget, so a
        third round could be killed by an invalid-plan counter rather than by
        the round cap.  The wall clock/stall detector is the real brake.
        """

        self._append(
            EventKind.CONTROL_DECISION,
            EventSource.GATE,
            {
                "decision": "replan_cap_reached",
                "reason": reason,
                "continued": True,
                "replans": self._replans,
            },
        )
        self._loop_notes.append(
            "Planning has failed repeatedly. Submit a much smaller plan "
            "(one target), or finish with what you have; the remaining gaps "
            "will be disclosed rather than hidden."
        )
        del self._loop_notes[:-5]

    def _disambiguate_expectations(
        self, steps: tuple[StepContract, ...]
    ) -> tuple[StepContract, ...]:
        """A planner may reuse a local ID for a different task in a later round."""
        reserved = {d.obligation.id: d.obligation for d in self._debt}
        if self._spec:
            reserved.update((o.id, o) for o in self._spec.obligations)
        if not reserved:
            return steps
        used = set(reserved) | {o.id for step in steps for o in step.expects}

        def distinct(item: Obligation) -> Obligation:
            prior = reserved.get(item.id)
            if prior is None or replace(prior, since_seq=item.since_seq) == item:
                return item
            suffix = 2
            while f"{item.id}#{suffix}" in used:
                suffix += 1
            name = f"{item.id}#{suffix}"
            used.add(name)
            return replace(item, id=name)

        return tuple(
            replace(step, expects=tuple(distinct(item) for item in step.expects))
            for step in steps
        )

    def _apply_plan(
        self, plan: Any, *, updated: bool, start_active: bool = True
    ) -> None:
        raw_steps = tuple(getattr(plan, "steps", ()))
        # A step can only prove what its own route can produce.  Dropping an
        # impossible expectation here — before the plan is recorded — keeps
        # the approved graph and the executed graph identical, and keeps the
        # repair loop from chasing a fact that will never exist.
        raw_steps, dropped = _drop_unprovable_expects(
            raw_steps, self._spec.write_scope if self._spec else None
        )
        if dropped:
            self._append(
                EventKind.CONTROL_DECISION,
                EventSource.GATE,
                {
                    "decision": "drop_unprovable_expects",
                    "dropped": list(dropped),
                },
            )
            self._loop_notes.append(
                "Plan expectations dropped because no receipt from that step "
                "can prove them: "
                + "; ".join(dropped[:4])
                + ". Do not re-add them; prove the behaviour with a `verify` "
                "step instead."
            )
            del self._loop_notes[:-5]
        # A concrete test step still owes a passing receipt when the planner
        # omitted expects. A search/read cannot discharge it.
        baseline = self._ledger.watermark()
        raw_steps = tuple(_require_planned_effects(step, baseline) for step in raw_steps)
        self._validate_steps(raw_steps)
        raw_steps = self._disambiguate_expectations(raw_steps)
        plan = replace(plan, steps=raw_steps)
        self._plan_since_seq = baseline
        steps = tuple(self._baseline_step(step, self._run_start_seq) for step in raw_steps)
        payload = {"plan": payloads.plan(plan, steps=steps)}
        if updated:
            self._append(EventKind.PLAN_UPDATED, EventSource.RUNTIME, payload)
        else:
            self._append(EventKind.PLAN_PROPOSED, EventSource.LLM, payload)
            self._append(EventKind.PLAN_ACCEPTED, EventSource.RUNTIME, payload)
        self._plan = plan
        self._plan_steps = steps
        self._closed_steps.clear()
        self._last_closed_step = None
        self._last_closed_verdicts = ()
        # A plan round adds or removes `expects`, so the obligation set moved.
        # Force the index to notice instead of trusting its old signature.
        self._obligation_signature = None
        # A re-plan supersedes the old plan's own obligations; retire any open
        # debt they left behind (see `_retire_superseded_plan_state`).
        self._retire_superseded_plan_state()
        if not start_active:
            self._active_step = None
            return
        self._active_step = self._select_ready_step()
        if self._active_step is not None:
            self._append(
                EventKind.STEP_STARTED,
                EventSource.RUNTIME,
                payloads.step(self._active_step, task_id=self._task_id()),
                step_id=self._current_step_id(),
            )

    @staticmethod
    def _validate_steps(steps: Sequence[StepContract]) -> None:
        ids = [step.id for step in steps]
        if len(ids) != len(set(ids)):
            raise ValueError("plan steps must have unique ids")
        known = set(ids)
        obligation_ids: list[str] = []
        for step in steps:
            for obligation in step.expects:
                if not obligation.id:
                    raise ValueError(
                        f"step {step.id} has an expectation without an id"
                    )
                obligation_ids.append(obligation.id)
            for dependency in step.depends_on:
                if dependency == step.id:
                    raise ValueError(
                        f"step {step.id} cannot depend on itself"
                    )
                if dependency not in known:
                    raise ValueError(
                        f"step {step.id} depends on unknown step {dependency}"
                    )
        if len(obligation_ids) != len(set(obligation_ids)):
            raise ValueError("plan expectations must have unique ids")
        _assert_acyclic(steps)

    def _retire_superseded_plan_state(self) -> None:
        """Retire plan-sourced debt a newer plan *satisfied*; carry the rest.

        A plan's expectations are its own commitments, not the durable
        contract.  When the model submits a new plan, or a new round replaces
        the steps, the old plan's obligations are superseded — but "superseded"
        must mean "a later fact satisfied it", not "the new plan stopped
        promising it".  Retiring an *unmet* obligation unconditionally is what
        let a re-plan shrink scope to one trivial edit and still deliver
        ``verified`` while the feature was unfinished (#462): round 1 promised
        e1/e2/e3, round 2 re-planned down to e1, and e2/e3 vanished from the
        obligation set.

        So each superseded plan obligation is re-evaluated against the ledger:

        * satisfied by a later fact -> retire (close its debt);
        * still unmet -> keep it as re-auditable debt, so the finalizer still
          checks it and it blocks delivery until a fact satisfies it.

        The re-auditable flag is ``acceptable=True``: ``_audit_obligations``
        merges such debt back into the audit, and ``_sync_debt`` closes it as
        "verified by a later fact" once the fact lands — the same path a
        carried-forward obligation would take if it were still in a plan.

        Only ``source == PLAN`` obligations are considered.  User/policy
        obligations (the intake contract) survive a re-plan untouched, so a
        re-plan can never erase the user's own requirements.
        """
        active = {
            obligation.id
            for step in self._plan_steps
            for obligation in step.expects
        }
        superseded = {
            debt.obligation.id
            for debt in self._debt
            if debt.obligation.source is ObligationSource.PLAN
            and debt.obligation.id not in active
        }
        if not superseded:
            return
        # Only when retiring a stale plan promise, creating and changing
        # the target are alternative evidence for the same outcome (#520).
        alternatives = {
            PropositionKind.FILE_CREATED: PropositionKind.FILE_CHANGED,
            PropositionKind.FILE_CHANGED: PropositionKind.FILE_CREATED,
        }
        candidates = []
        for debt in self._debt:
            item = debt.obligation
            if item.id in superseded:
                candidates.append(item)
                if item.kind in alternatives:
                    candidates.append(replace(item, kind=alternatives[item.kind]))
        retired = {
            verdict.obligation_id
            for verdict in self._obligation_verdicts(candidates)
            if verdict.status is VerdictStatus.SATISFIED
        }
        kept: list[Debt] = []
        for debt in self._debt:
            if debt.obligation.id not in superseded:
                kept.append(debt)
                continue
            if debt.obligation.id in retired:
                self._append(
                    EventKind.DEBT_CLOSED,
                    EventSource.GATE,
                    {
                        "obligation_id": debt.obligation.id,
                        "reason": "superseded by a later plan and now satisfied",
                        "stage": VerificationStage.V2.value,
                    },
                    step_id=self._current_step_id(),
                )
                continue
            # Still unmet: carry it forward as re-auditable debt.  The repair
            # budget resets with the round, so the carried debt starts fresh.
            kept.append(
                replace(
                    debt,
                    acceptable=True,
                    attempts=0,
                    reason="carried from an earlier plan round",
                )
            )
        self._debt = kept
        # Strip the superseded verdicts — both the retired ones (their debt is
        # gone) and the carried ones (they are re-audited fresh, and a stale
        # "no changed file fact" must not pre-empt that verdict).
        self._verdicts = [
            verdict for verdict in self._verdicts
            if verdict.obligation_id not in superseded
        ]
        for key in list(self._step_verdicts):
            self._step_verdicts[key] = [
                verdict for verdict in self._step_verdicts[key]
                if verdict.obligation_id not in superseded
            ]
        # The obligation set moved; force the index to re-derive it.
        self._obligation_signature = None

    def _baseline_step(self, step: StepContract, baseline: int) -> StepContract:
        expects = tuple(
            self._baseline_obligation(item, baseline) for item in step.expects
        )
        if expects == step.expects:
            return step
        return replace(step, expects=expects)

    def _baseline_obligation(
        self, obligation: Obligation, baseline: int | None = None
    ) -> Obligation:
        if obligation.since_seq:
            return obligation
        # Task scope, not round scope.  A fact produced in an earlier plan
        # round still belongs to this task: a later round that re-declares
        # ``file_changed(common.py)`` must see the write round 1 already
        # recorded, instead of reporting "no changed file fact" and pushing the
        # model to edit the same file again (observed on SmartBench #26 with
        # v4-pro: one bound V2 row and two unresolved V1 rows for one write).
        return replace(
            obligation, since_seq=self._run_start_seq if baseline is None else baseline
        )

    def _call_tool(self, action: CallTool) -> TaskResult | None:
        try:
            return self._call_tool_once(action)
        finally:
            # A one-shot approval must never survive the call, including
            # binding failures and gateway exceptions.
            self._revoke_grants()

    def _note_refusal(self, reason: str, capability: str) -> str:
        """Count a pre-dispatch refusal so it can be reported, not just logged."""

        key = f"{capability}:{reason.split(':')[0][:60]}"
        self._refusals[key] = self._refusals.get(key, 0) + 1
        return key

    def _reuse_write(self, action: CallTool, call: ToolCall) -> bool:
        """Reconcile repeated edits against this run's receipts and current bytes."""
        step = self._active_step
        if (
            (self._plan_rounds < 2 and not self._repair_attempts)
            or step is None
            or step.intent != action.intent
            or action.intent.capability is not Capability.EDIT
            or len(step.expects) != 1
        ):
            return False
        obligation = step.expects[0]
        probe = getattr(self._gateway, "matching_write", None)
        if obligation.kind is not PropositionKind.FILE_CHANGED or not callable(probe):
            return False
        workspace = self._spec.workspace if self._spec else ""
        path = str(Path(workspace or ".") / obligation.target)
        for fact in reversed(index_facts(self._ledger)):
            effect = fact.effect
            if not isinstance(effect, (FsWrite, FsDelete)):
                continue
            key = next(
                (p for p in effect.paths if p in (path, obligation.target)), None
            )
            if key is None:
                continue
            if fact.seq <= self._run_start_seq or not isinstance(effect, FsWrite):
                return False
            match = probe(call, obligation.target)
            if (
                not match
                or key not in (match[0], obligation.target)
                or effect.hashes.get(key) != match[1]
            ):
                return False
            if not effect.changed:
                # A no-op does not prove a change. Preserve the gap and
                # let the planner propose a different action.
                self._release_active_step(f"unchanged file matches no-op #{fact.seq}")
                return True
            if fact.seq > self._plan_since_seq:
                return False
            verdicts = self._controller.close_step(
                step, self._readonly, since_seq=self._plan_since_seq
            )
            if not verdicts or any(
                v.status is not VerdictStatus.SATISFIED
                or v.from_proposal
                or fact.fact_id not in v.fact_ids
                for v in verdicts
            ):
                return False
            self._append(
                EventKind.CONTROL_DECISION,
                EventSource.RUNTIME,
                {
                    "decision": "reuse_verified_write",
                    "receipt_seq": fact.seq,
                    "reason": f"unchanged file matches earlier write #{fact.seq}",
                },
                step_id=str(step.id),
            )
            self._close_step(step, verdicts=verdicts)
            self._sync_debt(verdicts)
            self._advance_step()
            return True
        return False

    def _call_tool_once(self, action: CallTool) -> TaskResult | None:
        binding = self._catalog.bind(action.intent)
        if binding.status is not BindingStatus.BOUND or binding.call is None:
            self._note_refusal(
                str(binding.reason or binding.status.value),
                action.intent.capability.value,
            )
            self._replans += 1
            self._append(
                EventKind.BINDING_FAILED,
                EventSource.GATE,
                {
                    "status": binding.status.value,
                    "candidates": list(binding.candidates),
                    "reason": binding.reason,
                },
                step_id=self._current_step_id(),
            )
            if self._replans > self._max_replans():
                self._note_replan_cap("no deterministic binding")
            self._transition(TaskPhase.REPLANNING, "no deterministic binding")
            self._transition(TaskPhase.RUNNING, "replan after binding failure")
            return None

        if self._reuse_write(action, binding.call):
            return None

        # Identical repetition is knowable before the call, so it is refused
        # before the call: there is nothing to learn from executing it again.
        repeat = self._stuck.note_call(
            binding.call.spec_name, binding.call.params,
            observes_workspace=action.intent.capability in (
                Capability.READ, Capability.SEARCH, Capability.VERIFY
            ),
        )
        if repeat is not None:
            self._note_refusal("identical_call", binding.call.spec_name)
            step = self._active_step
            if step is not None and step.intent == action.intent:
                # The bound action cannot repair itself. Leave the gap visible
                # and let the next step or a new plan supply different work.
                return self._release_active_step(repeat.detail)
            result = self._on_loop_signal(
                repeat.kind,
                repeat.detail,
                binding.call.spec_name,
                repeat.reason,
                repeat,
            )
            # Teaching is a request for a different proposal, not permission
            # to dispatch the very call that just exceeded the limit.
            if result is None or result is _SKIP_ACTION:
                return None
            return result

        self._transition(TaskPhase.TOOL_CALL, binding.call.spec_name)
        call = (
            binding.call
            if binding.call.call_id
            else replace(binding.call, call_id=f"call-{uuid.uuid4().hex[:12]}")
        )
        # Written before dispatch.  If the process dies inside the gateway,
        # this is the only record that one specific call may have run; the
        # receipt (same id) is what closes it.
        self._append(
            EventKind.TOOL_STARTED,
            EventSource.RUNTIME,
            {
                "call_id": call.call_id,
                "tool": call.spec_name,
                "params": mask_sensitive_params(dict(call.params)),
            },
            step_id=self._current_step_id(),
        )
        try:
            receipt = self._gateway.execute(call, self._services)
        except Exception as exc:  # noqa: BLE001 — a loop must not die on a tool
            # "Unknown", not "failed": an exception does not prove the side
            # effect did not happen (a timeout after a write, a killed child).
            # The interrupted record and a debt are how the next run sees it;
            # the call is never replayed automatically.
            message = f"{type(exc).__name__}: {exc}"
            self._transition(TaskPhase.RECONCILING, "tool raised")
            self._append(
                EventKind.TOOL_INTERRUPTED,
                EventSource.RUNTIME,
                {
                    "call_id": call.call_id,
                    "tool": call.spec_name,
                    "outcome": "unknown",
                    "reason": message,
                },
                step_id=self._current_step_id(),
            )
            self._append(
                EventKind.POLICY_DECISION,
                EventSource.GATE,
                {
                    "kind": PolicyDecisionKind.VETO.value,
                    "reason": f"tool execution failed: {message}",
                    "scope": [binding.call.spec_name],
                },
                step_id=self._current_step_id(),
            )
            return self._budget_block(
                "tool execution failed", (binding.call.spec_name,)
            )
        previous_check = self._failed_check
        self._failed_check = None
        payload = receipt_event_payload(receipt)
        self._append(
            EventKind.TOOL_RECEIPT,
            EventSource.TOOL,
            payload,
            step_id=self._current_step_id(),
        )
        if receipt.status is ReceiptStatus.OK:
            self._ok_receipts += 1
            # #420: the implicit V1 step is derived from what the receipt says
            # it wrote, not from the action's `targets` — an `apply_patch`
            # carries its paths inside the effect, and using the (empty) intent
            # targets produced "unverifiable" verdicts that blocked a delivery
            # which had actually succeeded.
            for effect in receipt.effects:
                if not isinstance(effect, FsWrite) or not effect.changed:
                    continue
                for path in effect.paths:
                    self._edit_steps.append(
                        (
                            len(self._edit_steps) + 1,
                            Obligation(
                                id=f"implicit-step-{len(self._edit_steps) + 1}",
                                kind=PropositionKind.FILE_CHANGED,
                                target=str(path),
                                since_seq=self._run_start_seq,
                            ),
                        )
                    )
        else:
            # #417: a failure is evidence, not a stop.  Put one actionable line
            # in the next view so the model changes something instead of
            # repeating the same call (which is how a turn used to die).
            from xenon.kernel.failure_advice import advice_for_failure

            advice = advice_for_failure(payload["receipt"])
            if advice:
                self._loop_notes.append(f"{receipt.tool}: {advice}")
                del self._loop_notes[:-5]
                # #421: an unobservable mechanism is a claim, not a feature.
                # The advice is recorded so an audit can answer "did a failure
                # actually teach the next step?" from the ledger alone.
                self._append(
                    EventKind.CONTROL_DECISION,
                    EventSource.GATE,
                    {
                        "decision": "teach_next_step",
                        "reason": advice,
                        "scope": [str(receipt.tool)],
                    },
                    step_id=self._current_step_id(),
                )
        if receipt.status is ReceiptStatus.DENIED:
            self._append(
                EventKind.POLICY_DECISION,
                EventSource.GATE,
                {
                    "kind": PolicyDecisionKind.VETO.value,
                    "reason": receipt.error or "permission denied",
                    "scope": [receipt.tool],
                },
                step_id=self._current_step_id(),
            )
        if any(isinstance(effect, (FsWrite, FsDelete)) for effect in receipt.effects):
            # A repeated edit can leave the same comparison result. Its final
            # observation must still follow the last tool receipt.
            self._probed_signature = ""
        self._tool_calls += 1
        self._transition(TaskPhase.RECONCILING, "receipt recorded")

        # Deterministic loop detection.  This runs on receipts only, so a run
        # that keeps making progress is never stopped by it — but a run that is
        # retrying the same wall with different arguments is stopped with a
        # *diagnosis* instead of being left to exhaust the step budget.
        signal = self._stuck.observe(receipt)
        if signal is not None:
            result = self._on_loop_signal(
                signal.kind,
                signal.detail,
                signal.tool or receipt.tool,
                signal.reason,
                signal,
            )
            if result is _SKIP_ACTION:
                # The receipt is recorded; only this action is skipped.  The
                # phase must still leave RECONCILING, or the next proposal
                # raises "illegal task transition: reconciling -> thinking"
                # and the run dies on a bookkeeping detail instead of
                # continuing.  Measured on a real run: 40 consecutive model
                # calls failed this way.
                self._transition(TaskPhase.RUNNING, "loop signal advice taken")
                return None
            if result is not None:
                return result
        elif self._stuck.no_progress_streak == 0:
            # No signal and this receipt taught something new: the run left
            # the loop (or never was in one).  The loop-teaching identity
            # resets, so a *later* loop is a fresh loop (#369).  Inside a
            # loop the identity is not reset — a same-signature repeat must
            # still kill the run after it was taught once.
            self._last_progress_at = self._clock()
            self._loop_taught.clear()
            # A genuinely new fact ends a stall, but never erases either
            # the turn's refusal totals or the operator's negative answers.
            self._stalled_refusals.clear()

        verdict = self._controller.reconcile(self._active_step, receipt)
        self._append(
            EventKind.STEP_VERDICT,
            EventSource.GATE,
            payloads.verdict_payload(verdict),
            step_id=self._current_step_id(),
        )
        self._note_step_verdict(self._current_step_id(), verdict)
        # V0 is receipt-level.  It becomes an obligation only when the active
        # step actually expects something; a failed exploratory read must not
        # poison delivery forever.
        obligation_receipt = bool(
            self._active_step is not None and self._active_step.expects
        )
        step_verdicts: tuple[Verdict, ...] = ()
        if obligation_receipt:
            self._verdicts.append(verdict)
            step_verdicts = (verdict,)
        if verdict.status is not VerdictStatus.VIOLATED:
            # #462: defer the close when the step still owes its own write.
            # An edit step whose intent carries concrete ``files``/``edits``
            # must apply them before its ``file_changed`` expectation can close
            # it — otherwise a same-file edit in an earlier step pre-satisfies
            # the expectation and this step is marked done after one read.
            if not self._owes_a_write(receipt):
                step_verdicts += self._close_active_step()
        exhausted = self._record_attempts(step_verdicts)
        self._sync_debt(step_verdicts)
        if exhausted:
            self._release_step_with_gaps(
                exhausted, "repair budget exhausted"
            )
            return None
        # Allow one retry of a failing planned check. Two consecutive
        # identical complete failures leave the step open as debt for a
        # different plan. Any intervening tool call breaks the streak.
        step = self._active_step
        if (
            step is not None and step.expects and step.intent == action.intent
            and action.intent.capability is Capability.VERIFY
            and receipt.status is ReceiptStatus.FAILED and len(receipt.effects) == 1
            and verdict.status is VerdictStatus.VIOLATED
        ):
            run = receipt.effects[0]
            if (isinstance(run, TestRun) and run.failed > 0 and run.cases
                    and run.case_coverage == "complete" and run.command):
                if previous_check and previous_check[0] is step and previous_check[1] == run:
                    return self._release_active_step("same test cases failed twice without a change")
                self._failed_check = (step, run)
        if any(
            item.status is VerdictStatus.VIOLATED for item in step_verdicts
        ):
            self._transition(TaskPhase.REPAIRING, verdict.reason or "violated")
        self._transition(TaskPhase.RUNNING, "next action")
        return None

    def _release_active_step(self, reason: str) -> TaskResult | None:
        """Close the active step even when its expectations are unmet.

        Releasing ends exploration, not verification: unresolved expectations
        become debt and exhaust the bounded repair budget, so a released step
        can never turn into a delivery on its own.
        """

        step = self._active_step
        if step is None:
            return None
        verdicts = self._controller.close_step(step, self._readonly)
        self._close_step(step, verdicts=verdicts, release_reason=reason)
        exhausted = self._record_attempts(verdicts)
        self._sync_debt(verdicts)
        if exhausted:
            self._release_step_with_gaps(
                exhausted, "repair budget exhausted"
            )
            return None
        self._advance_step()
        if any(
            item.status is VerdictStatus.VIOLATED for item in verdicts
        ):
            self._transition(TaskPhase.REPAIRING, reason or "step released")
        self._transition(TaskPhase.RUNNING, "step released")
        return None

    def _release_step_with_gaps(
        self, gaps: Sequence[str], reason: str
    ) -> None:
        """Retire a step whose repair budget ran out and keep the loop moving.

        The gap is not erased: the verdicts already opened debt and the next
        step (or the next plan round) sees it.  Killing the whole turn here is
        what made one stubborn step end a run that had real work behind it.
        """

        step = self._active_step
        payload = {
            "decision": "release_step_with_gaps",
            "gaps": list(gaps),
            "reason": reason,
        }
        self._append(
            EventKind.CONTROL_DECISION,
            EventSource.GATE,
            payload,
            step_id=self._current_step_id(),
        )
        if step is not None:
            # Scheduling must treat a released step as done; the ledger still
            # records that it was released with gaps, not satisfied.
            self._closed_steps.add(step.id)
        self._loop_notes.append(
            "A step was released with gaps: "
            f"{', '.join(gaps[:6]) or reason}. Address these in the next step; "
            "the task audit will re-open a plan round if they remain."
        )
        del self._loop_notes[:-5]
        if step is not None:
            self._advance_step()
        self._transition(TaskPhase.RUNNING, "step released with gaps")

    def _close_implicit_step(self) -> tuple[Verdict, ...]:
        """V1 for turns without a plan (#420).

        `direct`/`react` have no plan steps, so step-level verification had no
        home and never ran.  The turn itself is the step: every edit it made
        must have produced a file-change fact.  Same resolver, same event shape,
        same "matching, never judging" rule.
        """

        if self._plan_steps or not self._edit_steps:
            return ()
        verdicts = self._obligation_verdicts([item for _, item in self._edit_steps])
        for (step_id, _), verdict in zip(self._edit_steps, verdicts, strict=True):
            self._verdicts.append(verdict)
            self._append(
                EventKind.STEP_VERDICT,
                EventSource.GATE,
                payloads.verdict_payload(verdict),
                step_id=str(step_id),
            )
        self._sync_debt(verdicts)
        return verdicts

    def _obligation_verdicts(self, items: Sequence[Obligation]) -> tuple[Verdict, ...]:
        if type(self._controller) is DefaultController:
            return self._controller.obligation_verdicts(items, self._readonly)
        return tuple(
            self._controller._obligation_verdict(item, self._readonly) for item in items
        )

    def _owes_a_write(self, receipt: ToolReceipt) -> bool:
        """Whether the active step still has its own concrete edit to apply.

        A plan can split one file's change into several edit steps, and every
        one of them declares the same file-granular expectation
        (``file_changed <file>``).  The first step's write satisfies it, so the
        auto-close below would then mark the *later* steps "satisfied" after
        their first read — before they applied their own distinct edits (#462:
        six same-file edit steps closed with only two ``apply_patch`` calls).
        An edit step that carries ``files``/``edits`` content is done only once
        a receipt actually writes; a read must not close it.
        """

        step = self._active_step
        if step is None:
            return False
        intent = getattr(step, "intent", None)
        if (
            intent is None
            or getattr(intent, "capability", None) is not Capability.EDIT
            or not has_written_payload(intent)
        ):
            return False
        return not any(
            isinstance(effect, FsWrite)
            for effect in getattr(receipt, "effects", ()) or ()
        )

    def _close_active_step(self) -> tuple[Verdict, ...]:
        step = self._active_step
        if step is None or step.id in self._closed_steps:
            return ()
        verdicts = self._close_step(step)
        if step.id in self._closed_steps:
            self._advance_step()
        return verdicts

    def _close_step(
        self,
        step: StepContract,
        *,
        verdicts: tuple[Verdict, ...] | None = None,
        release_reason: str | None = None,
    ) -> tuple[Verdict, ...]:
        if verdicts is None:
            verdicts = self._controller.close_step(
                step, self._readonly, since_seq=self._plan_since_seq
            )
        rows = []
        for verdict in verdicts:
            self._verdicts.append(verdict)
            row = payloads.verdict_payload(verdict)
            rows.append(row)
            self._append(
                EventKind.STEP_VERDICT, EventSource.GATE, row, step_id=str(step.id)
            )
            self._note_step_verdict(step.id, verdict)
        # Releasing retires the step even when evidence is missing. Its
        # caller still records repair attempts and carries the debt forward.
        if release_reason is None and any(
            v.status is not VerdictStatus.SATISFIED for v in verdicts
        ):
            return verdicts
        self._closed_steps.add(step.id)
        self._append_step_verified(step)
        payload = {"step_id": step.id, "status": "satisfied", "verdicts": rows}
        if release_reason is not None:
            payload.update(status="released", reason=release_reason)
        self._append(
            EventKind.STEP_CLOSED, EventSource.GATE, payload, step_id=str(step.id)
        )
        self._last_closed_step = step
        self._last_closed_verdicts = verdicts
        return verdicts

    def _advance_step(self) -> None:
        self._active_step = self._select_ready_step()
        if self._active_step is not None:
            # A new step is new work: the previous step's no-progress streak
            # must not be charged against it.
            self._stuck.reset()
            self._append(
                EventKind.STEP_STARTED,
                EventSource.RUNTIME,
                payloads.step(self._active_step, task_id=self._task_id()),
                step_id=self._current_step_id(),
            )

    def _select_ready_step(self) -> StepContract | None:
        """Pick the first plan-ordered step whose dependencies are closed.

        This is a deterministic serial scheduler.  True parallel execution is
        a child-runtime concern (#204); it must not be faked by running two
        steps against the same workspace in this loop.
        """

        for step in self._plan_steps:
            if step.id in self._closed_steps:
                continue
            if all(
                dependency in self._closed_steps
                for dependency in step.depends_on
            ):
                return step
        return None

    def _close_remaining_steps(self, *, skip_commit: bool = False) -> None:
        for step in self._plan_steps:
            if step.id in self._closed_steps:
                continue
            if skip_commit and _is_commit_step(step):
                continue
            self._sync_debt(self._close_step(step))
        if all(step.id in self._closed_steps for step in self._plan_steps):
            self._active_step = None

    def _task_id(self) -> str:
        return self._spec.task_id if self._spec is not None else ""

    def _verified_paths(self, facts: tuple[Fact, ...] | None = None) -> tuple[str, ...]:
        if self._spec is None:
            return ()
        paths: set[str] = set()
        if facts is None:
            facts = index_facts(self._ledger)
        for fact in facts:
            if fact.seq <= self._run_start_seq:
                continue
            effect = fact.effect
            if isinstance(effect, FsWrite) and effect.changed:
                paths.update(effect.paths)
            elif isinstance(effect, FsDelete) and effect.changed:
                paths.update(effect.paths)
        return tuple(sorted(paths))

    def _baseline_paths(self) -> tuple[str, ...]:
        """Dirt this turn inherited rather than created.

        Read from the newest recorded probe so the answer is a ledger fact,
        not a fresh guess about the filesystem.
        """

        baseline: tuple[str, ...] = ()
        for event in self._ledger.read(EventKind.WORKSPACE_PROBED):
            if event.seq <= self._run_start_seq:
                continue
            payload = event.payload
            if isinstance(payload, dict):
                baseline = tuple(payload.get("baseline_paths") or ())
        return baseline

    def _attributed_paths(self) -> tuple[str, ...]:
        """Files this turn created, as observed by the newest probe.

        The kernel never sees inside a subprocess: a model that writes *and
        runs* a script leaves a write receipt for the script but none for its
        output.  The probe sees the output appear, so the delivery layer can
        tell "the turn produced this" apart from "the worktree was already
        dirty".  Read from the ledger, like the baseline, so replay agrees.
        """

        created: tuple[str, ...] = ()
        for event in self._ledger.read(EventKind.WORKSPACE_PROBED):
            if event.seq <= self._run_start_seq:
                continue
            payload = event.payload
            if isinstance(payload, dict):
                created = tuple(payload.get("created_paths") or ())
        return created

    def _probe_worktree(self) -> None:
        """Record one deterministic worktree observation, at most once per state.

        Without it, ``no_stray_changes`` can only ever abstain — the harness
        would be admitting it cannot tell even though the host can.  The probe
        is injected (the kernel never runs git) and the result becomes a
        receipt effect, so the answer is replayable from the ledger alone.
        """

        if self._worktree_probe is None or self._spec is None:
            return
        verified = tuple(self._verified_paths())
        try:
            probe = self._worktree_probe.probe(verified_paths=verified)
        except Exception:  # noqa: BLE001 — a broken probe must not block a run
            logger.warning("worktree probe failed", exc_info=True)
            return
        if probe is None:
            # No VCS here: record nothing, so the resolver honestly abstains.
            return
        signature = (
            f"{probe.head}:{probe.dirty_paths}:{probe.verified_paths}:"
            f"{probe.baseline_paths}:{probe.vcs_available}:{probe.file_states}"
        )
        if signature == self._probed_signature:
            return
        self._probed_signature = signature
        from xenon.ledger.events import effect_to_payload

        self._append(
            EventKind.WORKSPACE_PROBED,
            EventSource.RUNTIME,
            effect_to_payload(probe),
            step_id=self._current_step_id(),
        )

    def _start_next_round(
        self, strategy: Strategy, gaps: Sequence[str], reason: str
    ) -> None:
        """Begin another plan round with the previous round's gaps as input."""

        self._transition(TaskPhase.REPLANNING, reason or "plan round gaps")
        self._append(
            EventKind.CONTROL_DECISION,
            EventSource.GATE,
            {
                "decision": "start_next_plan_round",
                "round": self._plan_rounds + 1,
                "gaps": list(gaps),
                "reason": reason,
            },
        )
        # Round-scoped state only.  The ledger keeps every prior verdict; the
        # in-memory latest map must not let a superseded violation decide the
        # new round.
        self._closed_steps.clear()
        self._last_closed_step = None
        self._last_closed_verdicts = ()
        self._plan = None
        self._plan_steps = ()
        self._active_step = None
        # Retire plan-sourced debt before clearing verdicts: the old round's
        # plan obligations are superseded, and their open debt must not leak
        # into the new round (see `_retire_superseded_plan_state`).
        self._retire_superseded_plan_state()
        self._verdicts.clear()
        self._step_verdicts.clear()
        self._repair_attempts.clear()
        self._audit_rounds = 0
        self._forced_finish = False
        self._forced_finish_allowance = 0
        self._stuck.reset()
        self._loop_notes.append(
            f"Plan round {self._plan_rounds + 1}: the previous round left "
            f"these gaps: {', '.join(gaps[:8]) or 'unverified work'}. "
            "Plan to close them; do not repeat actions that produced no fact."
        )
        del self._loop_notes[:-5]
        reset = getattr(strategy, "reset_for_round", None)
        if callable(reset):
            reset()
        self._transition(TaskPhase.RUNNING, "plan round started")

    def _finish(self, action: Finish, strategy: Strategy) -> TaskResult | None:
        if self._spec is not None and (
            self._audit_rounds >= self._max_audit_rounds()
        ):
            return self._budget_block(
                "audit budget exhausted", ("audit",)
            )
        self._audit_rounds += 1
        claims = tuple(self._baseline_claim(item) for item in action.claims)
        claim_rows = [payloads.claim(item) for item in claims]
        for row in claim_rows:
            self._append(EventKind.CLAIM_PROPOSED, EventSource.LLM, row)

        self._close_implicit_step()
        # A Finish is also the last chance to close a plan.  Unexecuted steps
        # produce V1 violations, not an implicit "done".  Commit steps wait for
        # the finalizer so the commit is created from verified paths.
        self._close_remaining_steps(skip_commit=self._finalizer is not None)
        self._sync_debt(self._verdicts)
        self._probe_worktree()
        obligations = self._audit_obligations()
        proposal = self._collect_audit_proposal(obligations)
        preflight_audit = self._audit.audit(
            obligations,
            self._readonly,
            proposal=proposal,
            defer_commit=True,
        )
        preflight_rows = [payloads.verdict_payload(item) for item in preflight_audit.verdicts]
        self._append(
            EventKind.AUDIT_REPORTED,
            EventSource.GATE,
            payloads.audit(
                "preflight", claims=claim_rows, verdicts=preflight_rows,
                report=preflight_audit, debt=self._debt,
            ),
        )
        self._verdicts.extend(preflight_audit.verdicts)
        for row in preflight_rows:
            self._append(EventKind.STEP_VERDICT, EventSource.GATE, row)
        # #420: a task-level gap is the discrepancy the self-evolution layer
        # exists for.  ``_sync_debt`` opens a DEBT_OPENED event for every
        # unsatisfied verdict, and that is the lesson source (the proposer has
        # no ``claim_fact_mismatch`` branch — the old call here was silently
        # dropped, so #420's "lesson candidate" never existed).
        self._sync_debt(preflight_audit.verdicts)

        finalizer_outcome = self._invoke_finalizer(claims)
        self._close_remaining_steps()
        self._sync_debt(self._verdicts)

        conversational = self._answered_without_actions()
        if (
            self._spec is not None
            and self._spec.mode is not TaskMode.CHAT
            and not claims
            and not self._has_successful_receipt()
            and not self._has_workspace_evidence()
            # A task that never needed a tool is a conversation, not a failed
            # delivery: the plan came back empty and the model answered.  The
            # answer is still UNVERIFIED; there is simply no receipt to demand.
            and not conversational
        ):
            no_evidence = Verdict(
                obligation_id="task-evidence",
                stage=VerificationStage.V2,
                status=VerdictStatus.UNVERIFIABLE,
                reason="no successful tool receipt for this task",
            )
            self._verdicts.append(no_evidence)
            self._sync_debt((no_evidence,))
            return self._deliver_unverified(action.answer, claims, no_evidence)
        if conversational and action.answer:
            return self._deliver_unverified(action.answer, claims)

        self._transition(TaskPhase.AUDITING, "finish requested")
        # Empty claims produce no synthetic task verdict. V1 and coverage
        # still decide whether anything was actually verified.
        if type(self._controller) is DefaultController:
            checks, resolutions = self._controller.audit_many(claims, self._readonly)
        else:
            checks = tuple(
                self._controller.audit(claim, self._readonly, tuple(self._debt))
                for claim in claims
            )
            resolutions = tuple(
                self._controller.resolve(claim, self._readonly) for claim in claims
            )
        self._verdicts.extend(checks)
        resolution_rows = [payloads.resolution(item) for item in resolutions]
        for row in resolution_rows:
            self._append(EventKind.CLAIM_RESOLVED, EventSource.GATE, row)

        self._sync_debt(self._verdicts)
        final_audit = self._audit.audit(
            self._audit_obligations(), self._readonly, proposal=proposal
        )
        self._verdicts.extend(final_audit.verdicts)
        self._sync_debt(final_audit.verdicts)
        self._finalize_decision = self._run_finalize()
        check_rows = [payloads.verdict_payload(item) for item in checks]
        self._append(
            EventKind.AUDIT_REPORTED,
            EventSource.GATE,
            payloads.audit(
                "final", claims=claim_rows, verdicts=check_rows, resolutions=resolution_rows,
                report=final_audit, debt=self._debt,
            ),
        )

        latest = _latest_verdict_map(self._verdicts)
        decision = self._controller.decide(
            tuple(latest.values()), tuple(self._debt)
        )
        self._append(
            EventKind.CONTROL_DECISION,
            EventSource.GATE,
            {
                "kind": decision.kind.value,
                "reason": decision.reason,
                "obligation_ids": list(decision.obligation_ids),
            },
        )

        actionable = _actionable_plan_gaps(decision, latest, self._debt)
        if (
            actionable
            and self._plan is not None
            and self._plan_rounds < self._max_plan_rounds()
            and getattr(strategy, "planner", None) is not None
            and callable(getattr(strategy, "reset_for_round", None))
        ):
            # The audit is feedback, not a verdict on the turn: spend another
            # plan round on the gaps.  After the cap the answer is returned
            # with the gaps disclosed (below).
            self._start_next_round(strategy, actionable, decision.reason)
            return None

        delivery = {"answer": action.answer, "claims": claim_rows, "verdicts": check_rows}
        if decision.kind is not ControlDecisionKind.DELIVER:
            finalize = self._finalize_decision
            # Roll back only for *integrity*: a commit containing a path that
            # was never verified, or content that changed after verification.
            # An incomplete obligation is disclosed, not used to erase work.
            integrity_failure = bool(
                getattr(finalize, "hash_mismatches", ())
                or getattr(finalize, "unverified_paths", ())
            )
            if integrity_failure:
                rollback_block = self._rollback_delivery(finalizer_outcome)
                if rollback_block is not None:
                    return rollback_block

            # Evidence is a label, not a gate.  The run produced an answer and
            # the gaps are recorded; the turn ends normally and the answer is
            # returned with its evidence status.  Only execution brakes (loop,
            # timeout, cancel) stop a run below.
            return self._deliver_with_gaps(delivery, claims, resolutions, checks, decision)

        assert self._spec is not None
        finalize = self._finalize_decision
        assert finalize is not None and finalize.accepted
        self._transition(TaskPhase.DELIVERING, decision.reason)
        self._append(
            EventKind.DELIVERED,
            EventSource.RUNTIME,
            {
                **delivery,
                "finalize": {
                    "commit": finalize.commit_sha,
                    "verified_paths": list(finalize.verified_paths),
                    "unverified_paths": list(finalize.unverified_paths),
                    "attributed_paths": list(self._attributed_paths()),
                },
            },
        )
        self._transition(TaskPhase.DELIVERED, "accepted")
        sha = finalize.commit_sha or self._last_commit_sha()
        evidence = self._evidence_status(self._evidence_verdicts(checks))
        self._append(
            EventKind.FINALIZED,
            EventSource.RUNTIME,
            {"commit": sha, "evidence_status": evidence.value},
        )
        self._transition(TaskPhase.FINALIZED, "finalized")
        return self._result(
            accepted=True,
            evidence=evidence,
            answer=action.answer,
            claims=claims,
            resolutions=resolutions,
            finalize_sha=sha,
        )

    def _deliver_unverified(
        self, answer: str, claims: Sequence[Claim], missing: Verdict | None = None
    ) -> TaskResult:
        """Keep a missing receipt distinct from a turn that needed no tools."""
        reason = missing.reason if missing else "conversational answer"
        self._transition(TaskPhase.AUDITING, reason)
        rows = [payloads.verdict_payload(missing)] if missing else []
        audit = payloads.audit(
            "final", claims=[], verdicts=rows, debt=self._debt if missing else (),
        )
        delivery = {
            "answer": answer,
            "claims": [],
            "verdicts": rows,
            "finalize": {"commit": None, "verified_paths": []},
        }
        if missing:
            delivery["reason"] = reason
        else:
            audit["reason"] = "no tool work was required"
        self._append(EventKind.AUDIT_REPORTED, EventSource.GATE, audit)
        self._append(EventKind.DELIVERED, EventSource.RUNTIME, delivery)
        self._transition(TaskPhase.DELIVERING, reason)
        self._transition(
            TaskPhase.DELIVERED, "finished without evidence" if missing else reason
        )
        self._append(
            EventKind.FINALIZED,
            EventSource.RUNTIME,
            {"commit": None, "evidence_status": "unverified"},
        )
        self._transition(TaskPhase.FINALIZED, "finalized")
        return self._result(
            accepted=True, evidence=EvidenceStatus.UNVERIFIED, answer=answer, claims=claims,
        )

    def _deliver_with_gaps(
        self,
        delivery: dict[str, Any],
        claims: Sequence[Claim],
        resolutions: Sequence[Resolution],
        checks: Sequence[Verdict],
        decision: ControlDecision,
    ) -> TaskResult:
        """End the turn normally and label the answer's evidence.

        The answer is the deliverable; gaps are recorded next to it.  This is
        the difference between "the agent could not run" (an execution brake)
        and "the agent ran, and some of what it says is unproven".
        """

        reason = decision.reason or decision.kind.value
        self._append(
            EventKind.DELIVERED,
            EventSource.RUNTIME,
            {
                **delivery,
                "finalize": {
                    "commit": None,
                    "verified_paths": [],
                    # A gaps delivery still produced files this turn; the
                    # worktree panel should mark them "attributed", not
                    # "unverified", exactly like an accepted delivery.
                    "attributed_paths": list(self._attributed_paths()),
                },
                "gaps": list(decision.obligation_ids),
                "reason": reason,
            },
        )
        self._transition(TaskPhase.DELIVERING, reason)
        evidence = self._evidence_status(self._evidence_verdicts(checks))
        self._transition(TaskPhase.DELIVERED, "delivered with gaps")
        self._append(
            EventKind.FINALIZED,
            EventSource.RUNTIME,
            {
                "commit": None,
                "evidence_status": evidence.value,
                "gaps": list(decision.obligation_ids),
            },
        )
        self._transition(TaskPhase.FINALIZED, "finalized")
        return self._result(
            accepted=True,
            evidence=evidence,
            answer=delivery["answer"],
            claims=claims,
            resolutions=resolutions,
        )

    def _invoke_finalizer(self, claims: Sequence[Claim]) -> Any:
        if not self._preflight_delivery(claims):
            return None
        existing = self._last_commit_sha()
        # One staging attempt, one fact tuple. Never retain it across attempts.
        tip = self._readonly.watermark()
        facts = index_facts(self._readonly)
        verified = self._verified_paths(facts)
        baseline = self._baseline_paths()
        attributed = self._attributed_paths()
        if not verified and not existing:
            return None
        # Do not stage files whose last write/delete facts are already stale.
        # The normal postflight check still owns the final verdict.
        guard = self._finalize
        if type(guard) is FinalizeGuard:
            check, source = guard._check_facts, facts
        else:
            check, source = guard.check, self._readonly
        precheck = check(
            source,
            since_seq=self._run_start_seq,
            workspace=self._spec.workspace,
            allow_push=self._spec.allow_push,
        )
        if not precheck.accepted or self._readonly.watermark() != tip:
            return None
        self._append(
            EventKind.DELIVERY_ATTEMPTED,
            EventSource.RUNTIME,
            {
                "status": "intent",
                "verified_paths": list(verified),
                "attributed_paths": list(attributed),
                "existing_commit": existing,
                "claims": [item.id for item in claims],
            },
        )
        try:
            outcome = self._finalizer.finalize(
                verified_paths=verified,
                objective=self._spec.user_objective or self._spec.objective,
                task_id=self._spec.task_id,
                existing_commit_sha=existing,
                baseline_paths=baseline,
                attributed_paths=attributed,
            )
        except Exception as exc:  # noqa: BLE001 — finalizer failure is a block
            verdict = Verdict(
                obligation_id=_FINALIZER_OBLIGATION,
                stage=VerificationStage.V2,
                status=VerdictStatus.VIOLATED,
                reason=f"finalizer error: {exc}",
            )
            self._verdicts.append(verdict)
            self._sync_debt((verdict,))
            return None
        if not outcome.accepted:
            verdict = Verdict(
                obligation_id=_FINALIZER_OBLIGATION,
                stage=VerificationStage.V2,
                status=(
                    VerdictStatus.UNVERIFIABLE
                    if getattr(outcome, "unavailable", False)
                    else VerdictStatus.VIOLATED
                ),
                reason=outcome.reason or "finalizer rejected",
            )
            self._verdicts.append(verdict)
            self._sync_debt((verdict,))
            return outcome
        # The gate now stands behind the delivery.  Recording it as a verdict
        # is what lets a debt opened by an *earlier* rejection close: without
        # it, a transient worktree problem was permanent — the debt made
        # ``_preflight_delivery`` refuse to try again, so nothing could ever
        # close it and every later finish delivered "with gaps".
        satisfied = Verdict(
            obligation_id=_FINALIZER_OBLIGATION,
            stage=VerificationStage.V2,
            status=VerdictStatus.SATISFIED,
            reason="delivery finalized",
        )
        self._verdicts.append(satisfied)
        self._append(
            EventKind.STEP_VERDICT,
            EventSource.GATE,
            payloads.verdict_payload(satisfied),
        )
        if outcome.created and outcome.commit_sha:
            files = tuple(outcome.files)
            receipt = ToolReceipt(
                receipt_id=f"finalizer-{outcome.commit_sha[:12]}",
                call_id="finalizer",
                task_id=self._spec.task_id,
                tool="finalizer",
                status=ReceiptStatus.OK,
                step_id=self._current_step_id(),
                effects=(VcsCommit(sha=outcome.commit_sha, files=files),),
                declared_effects=(EffectKind.VCS_COMMIT,),
                observed_effects=(EffectKind.VCS_COMMIT,),
            )
            self._append(
                EventKind.TOOL_RECEIPT,
                EventSource.TOOL,
                receipt_event_payload(receipt),
                step_id=self._current_step_id(),
            )
        return outcome

    def _rollback_delivery(self, outcome: Any) -> TaskResult | None:
        if outcome is None:
            return None
        if not getattr(outcome, "created", False):
            return None
        sha = str(getattr(outcome, "commit_sha", "") or "")
        if not sha:
            return None
        rollback = getattr(self._finalizer, "rollback", None)
        if not callable(rollback):
            return self._delivery_rollback_failed(
                sha, "finalizer does not expose rollback"
            )
        try:
            ok, reason = rollback(sha)
        except Exception as exc:  # noqa: BLE001 — rollback failure is blocking
            return self._delivery_rollback_failed(
                sha, f"rollback raised: {exc}"
            )
        self._append(
            EventKind.DELIVERY_ATTEMPTED,
            EventSource.RUNTIME,
            {
                "status": "rolled_back" if ok else "rollback_failed",
                "commit": sha,
                "reason": reason,
            },
        )
        if ok:
            return None
        return self._delivery_rollback_failed(sha, reason or "rollback failed")

    def _delivery_rollback_failed(
        self, sha: str, reason: str
    ) -> TaskResult:
        verdict = Verdict(
            obligation_id=DELIVERY_ROLLBACK_OBLIGATION,
            stage=VerificationStage.V2,
            status=VerdictStatus.VIOLATED,
            reason=f"commit {sha} could not be rolled back: {reason}",
        )
        self._verdicts.append(verdict)
        self._sync_debt((verdict,))
        # A failed rollback is serious, but it is still a finding: the turn
        # finishes and the residue is disclosed with a CONTRADICTED label.
        self._transition(TaskPhase.BLOCKED, verdict.reason)
        return self._result(
            accepted=True,
            evidence=EvidenceStatus.CONTRADICTED,
        )

    def _preflight_delivery(self, claims: Sequence[Claim]) -> bool:
        """Check everything that can be decided before the delivery commit.

        ``COMMIT_CREATED`` is deferred: the finalizer is the only component
        that can create that fact.  Every other claim, all open debt and every
        current verdict must already be settled.
        """

        if self._spec is None or self._finalizer is None:
            return False
        if self._spec.mode is TaskMode.CHAT:
            return False
        # The delivery gate cannot be a precondition for attempting delivery.
        # Its own obligation is settled *by* the attempt, so treating an
        # earlier rejection as blocking made a transient worktree problem
        # permanent: no later round could retry, and the run ended "delivered
        # with gaps" even after the residue was gone.
        latest = _latest_verdict_map(self._verdicts)
        if any(
            item.status is not VerdictStatus.SATISFIED
            for key, item in latest.items()
            if key != _FINALIZER_OBLIGATION
        ):
            return False
        if any(
            debt.obligation.id != _FINALIZER_OBLIGATION for debt in self._debt
        ):
            return False
        existing = self._last_commit_sha()
        pending = [
            claim for claim in claims
            if existing or claim.kind is not PropositionKind.COMMIT_CREATED
        ]
        if type(self._controller) is DefaultController:
            resolutions = self._controller.resolve_many(pending, self._readonly)
        else:
            resolutions = (self._controller.resolve(c, self._readonly) for c in pending)
        return all(r.status is ResolutionStatus.BOUND for r in resolutions)

    def _collect_audit_proposal(
        self, obligations: Sequence[Obligation]
    ) -> AuditProposal | None:
        if self._audit_provider is None or not obligations:
            return None
        try:
            proposal = self._audit_provider.propose(
                tuple(obligations), self._readonly
            )
        except Exception as exc:  # noqa: BLE001 — proposal failure is not a pass
            self._append(
                EventKind.AUDIT_PROPOSED,
                EventSource.LLM,
                {"status": "error", "reason": str(exc)},
            )
            return None
        if proposal is None:
            return None
        if not isinstance(proposal, AuditProposal):
            self._append(
                EventKind.AUDIT_PROPOSED,
                EventSource.LLM,
                {
                    "status": "error",
                    "reason": "provider returned a non-AuditProposal value",
                },
            )
            return None
        self._append(
            EventKind.AUDIT_PROPOSED,
            EventSource.LLM,
            payloads.proposal(proposal),
        )
        return proposal

    def _audit_obligations(self) -> tuple[Obligation, ...]:
        """All obligations V2 must cover, in deterministic order."""

        found: list[Obligation] = []
        seen: set[str] = set()

        def add(obligation: Obligation) -> None:
            if not obligation.id or obligation.id in seen:
                return
            seen.add(obligation.id)
            found.append(self._baseline_obligation(obligation))

        if self._spec is not None:
            for obligation in self._spec.obligations:
                add(obligation)
        for step in self._plan_steps:
            for obligation in step.expects:
                add(obligation)
        # A debt that already carries a *concrete* violated verdict is decided:
        # re-auditing it can only replace the real reason ("worktree contains
        # unverified paths: notes.txt") with a generic "semantic claim needs a
        # coverage binder", which is exactly how a stray change used to be
        # reported.  The verdict still blocks; only the wording improves.
        violated = {
            item.obligation_id
            for item in _latest_verdicts(self._verdicts)
            if item.status is VerdictStatus.VIOLATED
        }
        for debt in self._debt:
            if debt.obligation.id in violated:
                continue
            if not debt.acceptable:
                # Opened by positive evidence of failure (a violated verdict),
                # so it already carries a concrete reason.  Re-auditing it as a
                # semantic claim can only replace that reason with "needs a
                # coverage binder" -- and after a round reset the violated
                # verdict is gone, so this is where a finalizer rejection used
                # to lose its meaning.  The debt still blocks; only the audit
                # is skipped.
                continue
            add(debt.obligation)
        return tuple(found)

    def _run_finalize(self) -> FinalizeDecision:
        assert self._spec is not None
        finalize = self._finalize.check(
            self._readonly,
            since_seq=self._run_start_seq,
            workspace=self._spec.workspace,
            allow_push=self._spec.allow_push,
        )
        self._append(
            EventKind.FINALIZE_STARTED,
            EventSource.RUNTIME,
            {
                "commit": finalize.commit_sha,
                "verified_paths": list(finalize.verified_paths),
                "unverified_paths": list(finalize.unverified_paths),
                "hash_mismatches": list(finalize.hash_mismatches),
                "reason": finalize.reason,
            },
        )
        if not finalize.accepted:
            verdict = Verdict(
                obligation_id=_FINALIZE_OBLIGATION,
                stage=VerificationStage.V2,
                status=VerdictStatus.VIOLATED,
                reason=finalize.reason or "finalize rejected",
            )
            self._verdicts.append(verdict)
            self._sync_debt((verdict,))
        return finalize

    # ── policies and limits ────────────────────────────────────────────

    def _append_step_verified(self, step: StepContract) -> None:
        """One aggregated step-level verification record per step.

        ``step_verdict`` carries individual decisions; this event is the summary
        the turn tree and reflection read, so "what did step verification say"
        is a single lookup instead of a fold over verdict events.
        """

        verdicts = tuple(
            _latest_verdict_map(self._step_verdicts.get(int(step.id), ())).values()
        )
        satisfied = bool(verdicts) and all(
            item.status is VerdictStatus.SATISFIED for item in verdicts
        )
        self._append(
            EventKind.STEP_VERIFIED,
            EventSource.GATE,
            {
                "step_id": step.id,
                "status": "satisfied" if satisfied else "unmet",
                "verdicts": [payloads.verdict_payload(item) for item in verdicts],
            },
            step_id=str(step.id),
        )

    def _note_step_verdict(self, step_id: Any, verdict: Verdict) -> None:
        """Remember a step-level verdict for the model view (#284+)."""

        try:
            key = int(step_id)
        except (TypeError, ValueError):
            return
        self._step_verdicts.setdefault(key, []).append(verdict)

    def _active_step_verdicts(self) -> tuple[Verdict, ...]:
        if self._active_step is None:
            return ()
        latest = _latest_verdict_map(
            self._step_verdicts.get(int(self._active_step.id), ())
        )
        return tuple(latest.values())

    def _obligations_status(self) -> tuple[dict[str, Any], ...]:
        """One row per task obligation: is it proven *right now*?

        The model needs this to know when to stop.  `debt` cannot carry it: an
        obligation that was never violated and never satisfied is absent from
        debt, which reads exactly like "done".

        V2 cannot supply it either.  V2 audits the model's finish claims, which
        do not exist until it finishes, so during the loop there are no V2
        verdicts to read.  Coverage is a different question — "does the ledger
        already show this happened?" — and it is answerable after any receipt.

        Answers come from a cache keyed by target.  It is rebuilt whenever the
        obligation set changes (a plan round, a new debt) and refreshed after
        each receipt, so a query costs a lookup rather than a ledger scan.
        """

        if self._spec is None:
            return ()
        self._ensure_obligation_index()
        self._refresh_obligations_if_stale()

        rows: list[dict[str, Any]] = []
        for obligation in self._spec.obligations:
            met = self._obligation_met.get(obligation.id, False)
            rows.append(
                {
                    "id": obligation.id,
                    "kind": obligation.kind.value,
                    "target": obligation.target,
                    "status": "satisfied" if met else "unproven",
                    "met": met,
                }
            )
        return tuple(rows)

    def _ensure_obligation_index(self) -> None:
        """Group obligations by target so a receipt touches only its own rows.

        Rebuilt whenever the set of obligations can have changed: the example
        that motivated it is a replan adding steps, which adds obligations the
        old index has never heard of.  A stale index does not answer "wrong",
        it answers "nothing to do" — the worst possible failure here.
        """

        if self._spec is None:
            return
        wanted = self._audit_obligations()
        signature = tuple((item.id, item.target) for item in wanted)
        if signature == getattr(self, "_obligation_signature", None):
            return
        self._obligation_signature = signature
        by_target: dict[str, list[Any]] = {}
        free: list[Any] = []
        for obligation in wanted:
            target = str(getattr(obligation, "target", "") or "")
            if target:
                by_target.setdefault(target, []).append(obligation)
            else:
                # A targetless obligation (``no_stray_changes``) cannot be
                # triggered by a receipt naming a path.  It is judged on read.
                free.append(obligation)
        self._obligations_by_target = by_target
        self._obligation_free = free
        self._obligations_seq = 0

    def _refresh_obligations_if_stale(self) -> None:
        """Re-judge when the ledger moved since the cache was computed."""

        try:
            current = int(self._readonly.watermark())
        except Exception:  # noqa: BLE001 — a ledger without a watermark is fine
            current = 0
        if current == self._obligations_seq:
            return
        self._refresh_obligations()
        self._obligations_seq = current

    def _refresh_obligations(self) -> None:
        """Re-judge the current obligation set against the ledger.

        One ``index_facts`` pass serves every obligation.  Calling ``resolve``
        per obligation would re-index the ledger per obligation, and the set is
        uncapped: a 30-step plan carries 30+ obligations, all re-judged after
        every receipt.
        """

        obligations = [
            item
            for group in self._obligations_by_target.values()
            for item in group
        ] + list(self._obligation_free)
        if not obligations:
            return
        claims = [
            Claim(
                id=obligation.id,
                kind=obligation.kind,
                target=str(getattr(obligation, "target", "") or ""),
                # V2 verdicts resolve with the obligation's ``expect``
                # constraints; dropping them here made this cache answer
                # BOUND for a receipt the audit calls UNRESOLVED (e.g. a
                # ``min_passed`` that was not met) — the model was told
                # "satisfied" and finished into a debt.
                expect=dict(getattr(obligation, "expect", {}) or {}),
                since_seq=int(getattr(obligation, "since_seq", 0) or 0),
            )
            for obligation in obligations
        ]
        try:
            resolutions = self._controller.resolve_many(claims, self._readonly)
        except Exception:  # noqa: BLE001 — coverage must never break a run
            return
        for obligation, resolution in zip(obligations, resolutions, strict=True):
            self._obligation_met[obligation.id] = (
                resolution.status is ResolutionStatus.BOUND
            )

    def _flush_parallel_answers(self) -> None:
        """Write state answers owed from the previous reply.

        Written at the top of the next round on purpose: the turn renders
        ``state_read`` rows that follow its event, so an answer written before
        the receipt would be ledgered and never shown.  These are answers, not
        turns -- ``state_read`` keeps them beside the event rather than
        replacing it.
        """

        if not self._pending_answers:
            return
        for text in self._pending_answers:
            self._append(
                EventKind.STATE_READ,
                EventSource.LLM,
                {"text": text},
                step_id=self._current_step_id(),
            )
        self._pending_answers.clear()

    def _drop_stale_notes(self) -> None:
        """Retire notes that described the reply the model already read.

        Persisting notes live until they are displaced; a fresh note is a
        statement about *this* turn and is retired as soon as the turn is
        delivered, so it can never contradict the event beside it.
        """

        if not self._fresh_notes:
            return
        self._loop_notes = [
            note for note in self._loop_notes if note not in self._fresh_notes
        ]
        self._fresh_notes.clear()

    def _record_strategy_notices(self, strategy: Any, action: Action) -> None:
        """Audit strategy-level proposals the runtime does not execute.

        Only reflection uses this today.  The record is informational: it can
        never satisfy an obligation or close a debt.
        """

        drain = getattr(strategy, "drain_notices", None)
        if not callable(drain):
            return
        for notice in drain() or ():
            if not isinstance(notice, Mapping):
                continue
            kind = str(notice.get("kind") or "reflection")
            if kind == "parallel":
                # The provider answered one turn with several tool calls while
                # the loop runs one action per turn.  The extras did not
                # execute, and the model -- not the ledger -- is the only one
                # that can decide whether they still matter.  Naming them in
                # the turn is what keeps a read-then-write task from turning
                # into a second round of reads.
                skipped = [str(item) for item in (notice.get("skipped") or ())]
                answered = [str(item) for item in (notice.get("answered") or ())]
                self._pending_answers.extend(answered)
                if skipped:
                    note = (
                        "Your last reply asked for "
                        f"{len(skipped) + 1} tool calls, but a turn runs "
                        "exactly one. These did NOT execute and produced no "
                        "result: " + ", ".join(skipped) + ". Re-issue any you "
                        "still need, one per turn."
                    )
                    self._loop_notes.append(note)
                    self._fresh_notes.add(note)
                    del self._loop_notes[:-5]
                continue
            if kind == "plan":
                self._append(
                    EventKind.PLAN_REVIEWED,
                    EventSource.LLM,
                    {
                        "decision": str(notice.get("decision") or ""),
                        "added_steps": int(notice.get("added_steps") or 0),
                        "reason": str(notice.get("reason") or ""),
                    },
                )
                continue
            if kind == "step":
                self._append(
                    EventKind.STEP_EXPLORED,
                    EventSource.LLM,
                    {
                        "decision": str(notice.get("decision") or ""),
                        "step_id": notice.get("step"),
                        "calls": int(notice.get("calls") or 0),
                    },
                    step_id=(
                        str(notice.get("step"))
                        if notice.get("step") is not None
                        else None
                    ),
                )
                continue
            self._append(
                EventKind.REFLECTION_PROPOSED,
                EventSource.LLM,
                {
                    "decision": str(notice.get("decision") or ""),
                    "capability": str(notice.get("capability") or ""),
                    "round": int(notice.get("round") or 0),
                    "action": action.kind.value,
                },
            )

    @staticmethod
    def _approval_key(action: CallTool | RequestEscalation) -> str:
        # An appeal changes the explanation, not the operation. Include
        # routing hints and explicit targets so distinct calls stay distinct.
        intent = action.intent
        return call_signature(
            intent.capability.value,
            {
                "params": dict(intent.params),
                "targets": intent.targets,
                "prefer": intent.prefer,
            },
        )

    def _tool_refusal(self, action: CallTool) -> str:
        """Ask the gateway before opening either kind of approval panel."""
        preflight = getattr(self._gateway, "preflight", None)
        if not callable(preflight):
            return ""
        try:
            detail = str(preflight(action) or "")
        except Exception:  # noqa: BLE001 — advisory only, dispatch still enforces policy
            return ""
        return f"tool boundary refuses this call: {detail}" if detail else ""

    def _check_policies(
        self, view: Any, action: Action, *, can_adapt: bool = True
    ) -> Any:
        if self._declined_calls and isinstance(action, (CallTool, RequestEscalation)):
            declined = self._declined_calls.get(self._approval_key(action))
            if declined is not None:
                # No new gate, vote, lesson or grant. The original decision
                # remains in the ledger. Leave alternative actions available.
                self._revoke_grants()
                blocked = self._refuse_and_continue(
                    action, declined, EventSource.GATE, can_adapt=can_adapt,
                    cause="previously_declined",
                    advice=" This request was already declined. Use a different read or report the gap.",
                )
                return _POLICY_REFUSED if blocked is None else blocked
        for policy in self._policies:
            decision = policy.check(view, action)
            if decision.kind is PolicyDecisionKind.ALLOW:
                # A grant answering is a recorded decision, not silence (#373):
                # a replay must explain "why this was not asked".  Routine
                # allows (workspace edits, safe tests) stay quiet as before.
                if str(decision.reason).startswith(
                    ("session grant:", "scoped grant:")
                ):
                    self._append(
                        EventKind.POLICY_DECISION,
                        EventSource.GATE,
                        {
                            "kind": PolicyDecisionKind.ALLOW.value,
                            "reason": decision.reason,
                            "scope": list(decision.scope),
                            "ttl_seconds": decision.ttl_seconds,
                        },
                    )
                continue
            if (
                decision.kind is PolicyDecisionKind.REQUIRE_APPROVAL
                and isinstance(action, CallTool)
                and (refusal := self._tool_refusal(action))
            ):
                self._revoke_grants()
                blocked = self._refuse_and_continue(
                    action, refusal, EventSource.GATE, can_adapt=can_adapt,
                    advice=" Approval cannot fix this. Use an available alternative.",
                )
                return _POLICY_REFUSED if blocked is None else blocked
            # One id across "opened" and "resolved", so the wait can be measured
            # instead of inferred from adjacency (`gate_wait_ms`, #131 §7).
            gate_id = (
                f"gate-{uuid.uuid4().hex[:12]}"
                if decision.kind is PolicyDecisionKind.REQUIRE_APPROVAL
                else ""
            )
            self._append(
                EventKind.POLICY_DECISION,
                EventSource.GATE,
                {
                    "kind": decision.kind.value,
                    "capability": (
                        action.intent.capability.value
                        if isinstance(action, CallTool)
                        else type(action).__name__
                    ),
                    "reason": decision.reason,
                    "scope": list(decision.scope),
                    "ttl_seconds": decision.ttl_seconds,
                    # The code travels with the decision that produced it.
                    "cause": decision.cause or "unknown",
                    **({"gate_id": gate_id} if gate_id else {}),
                },
            )
            if decision.kind is PolicyDecisionKind.REQUIRE_APPROVAL:
                approved, approval_reason = self._request_approval(
                    view, action, decision
                )
                self._append(
                    EventKind.USER_APPROVAL,
                    EventSource.USER,
                    {
                        "approved": approved,
                        "reason": approval_reason,
                        "gate_id": gate_id,
                        "scope": list(decision.scope),
                        "tool": (
                            action.intent.capability.value
                            if isinstance(action, CallTool)
                            else type(action).__name__
                        ),
                    },
                )
                if not approved:
                    # Self-evolution (slice 2): a human refusal is a preference
                    # signal.  Propose, do not store — the model never writes
                    # its own lesson.
                    self._propose_lesson(
                        "user_approval",
                        {
                            "approved": False,
                            "tool": (
                                action.intent.capability.value
                                if isinstance(action, CallTool)
                                else type(action).__name__
                            ),
                            "reason": approval_reason,
                        },
                    )
                if approved and self._grant_approval(
                    policy, decision, action
                ):
                    continue
                if approved:
                    approval_reason = (
                        "approval could not be scoped to a target; "
                        "denied fail-closed"
                    )
                self._revoke_grants()
                # A refusal is an outcome of *this action*, not of the task.
                # Returning a blocked result here is what made a single denied
                # shell call kill a multi-step run (#423).  The action still
                # never executes; the loop just gets a chance to choose another
                # route (search/read/edit, or ask the user).
                blocked = self._refuse_and_continue(
                    action,
                    approval_reason or "approval denied",
                    EventSource.USER,
                    can_adapt=can_adapt,
                    cause="needs_approver",
                )
                return _POLICY_REFUSED if blocked is None else blocked
            # Self-evolution: an automatic veto is a harness-judged failure of
            # one capability, not of the whole task.  Proposing here is what
            # gives the lesson a subject (``shell``, ``vcs``…), so a later task
            # can ask whether the lesson concerns it at all.  Without this,
            # policy vetoes were the one failure kind that never became a
            # lesson.
            self._propose_lesson(
                "policy_decision",
                {
                    "kind": PolicyDecisionKind.VETO.value,
                    "capability": (
                        action.intent.capability.value
                        if isinstance(action, CallTool)
                        else type(action).__name__
                    ),
                    "reason": decision.reason,
                    "scope": list(decision.scope),
                },
            )
            self._revoke_grants()
            blocked = self._refuse_and_continue(
                action,
                decision.reason or "policy blocked",
                EventSource.GATE,
                can_adapt=can_adapt,
                cause=decision.cause or "permission_denied",
            )
            return _POLICY_REFUSED if blocked is None else blocked
        return None

    def _refuse_and_continue(
        self,
        action: Action,
        reason: str,
        source: EventSource,
        *,
        can_adapt: bool = True,
        advice: str = "",
        cause: str = "",
    ) -> TaskResult | None:
        """Record a refused action and let the loop try a different one.

        A refusal is not a task failure, but a run that only ever hits the same
        wall must still stop: the cap keeps "continue, don't block" from
        becoming an infinite loop.
        """

        capability = (
            action.intent.capability.value
            if isinstance(action, (CallTool, RequestEscalation))
            else type(action).__name__
        )
        key = self._note_refusal(reason, capability)
        count = self._stalled_refusals.get(key, 0) + 1
        self._stalled_refusals[key] = count
        # A kernel veto is a decision with a form of appeal.  Saying only
        # "choose something else" is how a real run hit ``read-only mode``
        # twice, answered from the truncated layout, and never raised the
        # approval the user expected ("这里没有弹出授权").  A human refusal is
        # different: they already said no, so re-asking is not advice.
        appeal = advice or (
            " If the task genuinely needs exactly this call, ask for it with "
            "`request_escalation` (same capability and params): the user "
            "decides, and a granted call runs once."
            if source is EventSource.GATE
            else " The user said no; do not ask for this same call again."
        )
        self._loop_notes.append(
            f"{capability}: refused by policy ({reason}). This action did not "
            f"run. Do not repeat it;{appeal}"
        )
        del self._loop_notes[:-5]
        self._append(
            EventKind.CONTROL_DECISION,
            source,
            {
                "decision": "refuse",
                "reason": reason,
                "scope": [capability],
                "continued": can_adapt and count < _MAX_POLICY_REFUSALS,
                "refusal_count": self._refusals[key],
                "refusals_since_progress": count,
                # The code is chosen where the cause is known; a caller that has
                # to parse `reason` is one rewording away from being wrong.
                "cause": cause or "unknown",
            },
            step_id=self._current_step_id(),
        )
        if can_adapt and count < _MAX_POLICY_REFUSALS:
            return None
        self._transition(
            TaskPhase.BLOCKED,
            f"policy refused {capability} {count} times: {reason}",
            extra={"cause": cause or "unknown"},
        )
        return self._result(
            accepted=False,
            evidence=EvidenceStatus.ABSTAINED,
        )

    def _request_escalation(
        self, view: Any, action: RequestEscalation
    ) -> TaskResult | None:
        """A model's formal request for one call this turn would refuse (#392).

        Order matters: hard rules first (never prompt for the un-approvable),
        then plan mode (a plan-only turn must have no side effects, so asking
        there would break the contract), then the terminal check, and only then
        the human.  An approval becomes a one-shot ``ScopedGrant`` that the
        next ``call_tool`` consumes and the gateway call's ``finally`` revokes.
        """

        capability = action.intent.capability
        # The policy owns the authoritative target set (``approve()`` re-derives
        # it); this copies the model's own declaration only so the ledger can
        # show *what* was requested alongside *why*.
        scope = (
            capability.value,
            *tuple(str(item) for item in action.intent.targets),
        )

        def _refuse(reason: str, *, cause: str = "unknown") -> TaskResult:
            self._append(
                EventKind.POLICY_DECISION,
                EventSource.GATE,
                {
                    "kind": PolicyDecisionKind.VETO.value,
                    "reason": reason,
                    "scope": list(scope),
                    "cause": cause,
                },
            )
            self._transition(TaskPhase.BLOCKED, reason, extra={"cause": cause})
            return self._result(
                accepted=False, evidence=EvidenceStatus.ABSTAINED
            )

        # Plan mode never reaches this handler: the loop refuses any non-plan
        # action in a plan-only task *before* dispatch, so there is nothing to
        # escalate and no one is asked.  Kept out of here on purpose — a second
        # check would be unreachable code pretending to be a guard.
        for policy in self._policies:
            refuse = getattr(policy, "refuse_escalation", None)
            if not callable(refuse):
                continue
            try:
                hard = str(refuse(action.intent) or "")
            except Exception:  # noqa: BLE001 — a broken policy fails closed
                hard = "policy could not evaluate the escalation"
            if hard:
                return _refuse(hard)
        # The tool boundary is not the permission policy.  An approval that
        # the tool then refuses is a yes that buys nothing: a measured run
        # approved ``python -c ...`` here, the receipt came back
        # "blocked by the host security filter", and the model re-asked twice
        # until the refusal cap blocked the whole turn.  Ask the tool itself
        # first; if it will always refuse, say so now and name a runnable
        # alternative (the refusal text already does), so the model routes
        # around the wall instead of paying for an approval to meet it.
        call = CallTool(action.intent)
        refusal = self._tool_refusal(call)
        if refusal:
            return self._refuse_and_continue(
                action, refusal, EventSource.GATE,
                advice=" Approval cannot fix this. Use an available alternative.",
            )

        if self._approval is None:
            # "Nobody could be asked" is a property of the environment, not a
            # verdict on the task.  Blocking here returned ABSTAINED and threw
            # away every step already taken: on the reference machine 23 of the
            # 24 multi-step tasks that never delivered had ended on exactly
            # this line, most of them after the work was already correct and
            # only `pytest` was left.  It is the same mistake #423 fixed one
            # branch above -- a refusal is an outcome of *this action*.
            #
            # What stays true: the call never runs, and the reason still names
            # the two ways to grant it.  A human who *did* answer "no" keeps
            # the hard stop below: that is a decision, not a missing channel.
            blocked = self._refuse_and_continue(
                action,
                "escalation needs an approver: no interactive terminal; "
                "re-run with --permission bypass or from a TTY",
                EventSource.GATE,
                cause="needs_approver",
                advice=(
                    " No approver exists in this run, so asking again cannot "
                    "help. Either use the structured verify (workspace paths, "
                    "no command) or finish with the gap recorded."
                ),
            )
            return blocked
        decision = PolicyDecision(
            kind=PolicyDecisionKind.REQUIRE_APPROVAL,
            reason=f"escalation requested: {action.reason}",
            scope=scope,
            ttl_seconds=None,
        )
        # This path has no opening POLICY_DECISION, so the timestamp travels
        # with the approval itself; without it the wait would be unmeasurable.
        opened_at = time.time()
        approved, approval_reason = self._request_approval(view, call, decision)
        self._append(
            EventKind.USER_APPROVAL,
            EventSource.USER,
            {
                "approved": approved,
                "reason": approval_reason,
                "scope": list(scope),
                "tool": capability.value,
                "escalation": True,
                "opened_at": opened_at,
            },
        )
        if not approved:
            self._propose_lesson(
                "user_approval",
                {
                    "approved": False,
                    "tool": capability.value,
                    "reason": approval_reason,
                },
            )
            return _refuse(
                f"escalation denied ({capability.value}): {approval_reason}"
            )
        if not self._grant_for_escalation(decision, call):
            return _refuse(
                "escalation approved but could not be scoped to a target; "
                "denied fail-closed"
            )
        # The call itself happens on the *next* action, so the model sees the
        # granted boundary in a fresh view instead of us executing implicitly.
        # A grant is bounded to the exact call: say so, or the model refines the
        # command (real run: it added `$ProgressPreference=...`) and the grant
        # no longer matches — a correct refusal that reads as a mystery.
        detail = ""
        for policy in self._policies:
            describe = getattr(policy, "escalation_scope", None)
            if callable(describe):
                try:
                    detail = str(describe(action.intent) or "")
                except Exception:  # noqa: BLE001 — a note must not fail a run
                    detail = ""
                if detail:
                    break
        self._loop_notes.append(
            f"Escalation approved for exactly this call: "
            f"{capability.value}"
            + (f" `{detail[:160]}`" if detail else "")
            + ". Propose that exact call next; any other command is refused."
        )
        del self._loop_notes[:-5]
        self._transition(TaskPhase.RUNNING, f"escalation granted: {capability.value}")
        return None

    def _grant_for_escalation(self, decision: Any, action: Action) -> bool:
        granted = False
        for policy in self._policies:
            if self._grant_approval(policy, decision, action):
                granted = True
        return granted

    def _request_approval(
        self, view: Any, action: Action, decision: Any
    ) -> tuple[bool, str]:
        if self._approval is None:
            return False, "no approval provider; denied fail-closed"
        try:
            approved = self._approval.request(view, action, decision)
            if not isinstance(approved, bool):
                return False, "invalid approval response; denied fail-closed"
        except Exception as exc:  # noqa: BLE001 — approval UI must fail closed
            logger.warning("approval provider failed", exc_info=True)
            return False, f"approval provider failed: {exc}"
        if approved:
            scope = str(getattr(self._approval, "last_scope", "") or "")
            if scope in {"session", "scoped"}:
                self._remember_grant(action, decision, scope)
            return True, decision.reason or "user approval"
        # The provider knows *why* it said no (rejected / cancelled / no UI).
        # Losing that turns a blocked run into a mystery.
        reason = str(
            getattr(self._approval, "last_reason", "")
            or decision.reason
            or "user denied approval"
        )
        if isinstance(action, CallTool):
            self._declined_calls[self._approval_key(action)] = reason
        return False, reason

    def _remember_grant(
        self, action: Action, decision: Any, scope: str
    ) -> None:
        """Act on a "remember this" answer for the rest of *this* run.

        Design doc §9 defines three answers: once / allow (tool + path, timed) /
        deny.  The front-end records the ``allow`` answer in its ``GrantBook``
        — the single memory — and the kernel receives plain values.  What
        happens here is only the in-run part: a timed answer must apply to the
        calls that follow in the same task, so it is added to this run's
        policy.  The kernel keeps no copy afterwards.

        It used to append ``GRANT_ADDED`` to the ledger, which made a "session"
        answer outlive the process.  The approval itself is still on the record
        as ``USER_APPROVAL``, and a later call it covers records a
        ``POLICY_DECISION`` whose reason names the grant, so a replay can still
        answer "why was this not asked?" without the grant being restorable.

        It is never evidence — it does not touch claims, verdicts or status.
        """

        from xenon.kernel.session_grants import ALLOW, grant_from_choice

        if scope not in {"session", "scoped"}:
            # "本次允许" applies to the call in flight only; the panel already
            # authorized it and the tool fence was opened for it.
            return
        intent = getattr(action, "intent", None)
        capability = getattr(intent, "capability", None)
        if capability is None:
            return
        spec = self._spec
        workspace = spec.workspace if spec is not None else ""
        targets = tuple(str(item) for item in getattr(decision, "scope", ())[1:])
        if not targets:
            # A shell/verify decision names no path target; the command text IS
            # the execution path the human saw.  Without this fallback the
            # "allow" could not be represented at all and the next command was
            # asked about again.  The param key is spelled indirectly for the
            # same reason as ``policies._CMD_KEY``: the kernel purity guard
            # treats the literal as a tool name.
            params = getattr(intent, "params", {}) or {}
            command = str(params.get(_CMD_PARAM) or "").strip()
            if command:
                targets = (command,)
        grant = grant_from_choice(
            ALLOW,
            capability=capability,
            targets=targets,
            workspace=workspace,
            reason=str(getattr(decision, "reason", "") or ""),
        )
        if grant is None:
            return
        for policy in self._policies:
            add = getattr(policy, "grant", None)
            if callable(add):
                try:
                    add(grant.as_scoped())
                except Exception:  # noqa: BLE001 — a grant must not break a run
                    logger.warning("policy could not take the grant", exc_info=True)

    def _grant_approval(
        self, policy: Any, decision: Any, action: Action
    ) -> bool:
        approve = getattr(policy, "approve", None)
        if not callable(approve):
            # A custom policy may authorize the action itself; no grant is
            # needed.  PermissionPolicy always exposes approve().
            return True
        try:
            grants = tuple(approve(decision, action))
        except Exception:  # noqa: BLE001 — a broken grant must fail closed
            logger.warning("policy grant failed", exc_info=True)
            return False
        if not grants:
            return False
        self._approved_grants.extend(grants)
        return True

    def _revoke_grants(self) -> None:
        if not self._approved_grants:
            return
        grants = tuple(self._approved_grants)
        self._approved_grants.clear()
        for policy in self._policies:
            revoke = getattr(policy, "revoke", None)
            if not callable(revoke):
                continue
            try:
                revoke(grants)
            except Exception:  # noqa: BLE001 — best effort; grants have TTL too
                logger.warning("policy revoke failed", exc_info=True)

    def post_user_input(
        self,
        text: str,
        *,
        kind: str = "constraint",
        scope: str = "task",
        target_seq: int = 0,
    ) -> int:
        """Record one operator input; the loop consumes it at the next boundary.

        This is a write to the ledger, not a mutation of runtime state, so a
        front-end cannot change behaviour by holding a reference — it can only
        add a fact.
        """

        payload = parse_steering(text, kind=kind, scope=scope, target_seq=target_seq)
        event = self._append(EventKind.USER_INPUT, EventSource.USER, payload)
        return int(getattr(event, "seq", 0) or 0)

    def note_usage(
        self,
        payload: Mapping[str, Any],
        *,
        model: str = "",
        phase: str = "",
    ) -> None:
        """Fold one provider usage report into the task's spend.

        Called by the harness bridge; also callable directly in tests so the
        accounting path needs no live model.  ``model`` and ``phase`` are
        supplied by whoever owns the call: the usage object knows the token
        counts but not which role spent them.
        """

        normalised = usage_payload(payload, model=model, phase=phase)
        self._usage.add(normalised)
        # A model answer is progress even when it takes minutes (v4-pro
        # produced a 50k-token plan and was then mistaken for a stalled run).
        # The stall brake measures "no model output and no new fact", not raw
        # wall time.
        self._last_progress_at = self._clock()
        self._append(
            EventKind.MODEL_USAGE,
            EventSource.LLM,
            {
                **normalised,
                "cumulative_total": self._usage.total,
            },
        )

    def usage(self) -> dict[str, int]:
        return self._usage.as_dict()

    def attach_steering_source(self, source: Any) -> None:
        """Register a callable returning pending operator texts.

        The source is a *transport* (a queue a front-end writes to), never the
        record: whatever it yields is turned into ledger events here, by the
        same single writer that owns every other event.  A front-end therefore
        cannot change behaviour without leaving a trace.
        """

        self._steering_source = source

    def _drain_steering_source(self) -> int:
        source = self._steering_source
        if source is None:
            return 0
        written = 0
        while True:
            try:
                item = source()
            except Exception:  # noqa: BLE001 — a broken UI must not stop a run
                break
            if item is None:
                break
            text = item if isinstance(item, str) else str(item.get("text") or "")
            kind = "constraint" if isinstance(item, str) else str(
                item.get("kind") or "constraint"
            )
            scope = "task" if isinstance(item, str) else str(
                item.get("scope") or "task"
            )
            try:
                self.post_user_input(text, kind=kind, scope=scope)
            except Exception:  # noqa: BLE001 — skip malformed operator input
                continue
            written += 1
        return written

    def _consume_steering(self) -> int:
        """Apply operator inputs written since the last action boundary.

        Reading happens only here, so an input can never land inside a tool
        call: it takes effect at the same place a model action would.
        """

        self._drain_steering_source()
        applied = self._steering.consume(self._readonly.read())
        if applied:
            self._append(
                EventKind.CONTROL_DECISION,
                EventSource.RUNTIME,
                {
                    "kind": "steering",
                    "consumed": applied,
                    "up_to_seq": self._steering.consumed_up_to,
                    "constraints": len(self._steering.constraints),
                },
            )
        return applied

    def steering_state(self) -> SteeringState:
        """Read-only view of what the loop has been told (for UI and tests)."""

        return self._steering

    def _record_workspace_layout(self, spec: TaskSpec) -> None:
        """Record the tree once, so the model navigates instead of guessing.

        This is the difference between "here is your workspace path" and "here
        is what is in it".  A real run wrote a test path that did not exist,
        got ``path does not exist`` twice, and abandoned the step; the answer
        was in the directory listing the whole time.

        Only a chat task is skipped: it is not about a workspace at all.
        """

        if spec.mode is TaskMode.CHAT:
            return
        from xenon.kernel.workspace import describe_workspace

        focus = tuple(
            obligation.target
            for obligation in spec.obligations
            if obligation.target
        )
        try:
            layout = describe_workspace(spec.workspace, focus_paths=focus)
        except Exception:  # noqa: BLE001 — a broken listing must not stop a run
            logger.warning("workspace layout probe failed", exc_info=True)
            return
        rendered = layout.render()
        if not rendered:
            return
        self._append(
            EventKind.WORKSPACE_LAYOUT,
            EventSource.RUNTIME,
            {
                "root": layout.root,
                "rendered": rendered,
                "dirs": [entry.path for entry in layout.entries],
                "test_dirs": list(layout.test_dirs),
                "test_files": list(layout.test_files),
                "manifests": list(layout.manifests),
                "truncated": layout.truncated,
            },
        )

    def _note_session_context(self) -> None:
        """Record what reference material the model was given (once per set).

        The content itself is not copied into the ledger — a memory may be
        private — but labels, sizes and a digest are enough to answer "did the
        rules reach the model, and were they the rules I meant?" during replay.
        """

        blocks = tuple(getattr(self._spec, "context_blocks", ()) or ())
        if not blocks:
            return
        digest = hashlib.sha256(
            chr(0).join(f"{label}{chr(0)}{text}" for label, text in blocks).encode(
                "utf-8"
            )
        ).hexdigest()
        if digest == self._context_digest:
            return
        self._context_digest = digest
        self._append(
            EventKind.SESSION_CONTEXT,
            EventSource.RUNTIME,
            {
                "blocks": [
                    {"label": label, "chars": len(text)} for label, text in blocks
                ],
                "total_chars": sum(len(text) for _label, text in blocks),
                "digest": digest[:16],
            },
        )

    def _view_for(self, spec: TaskSpec) -> ModelView:
        """Assemble the deterministic view from the current runtime state.

        One place to enumerate the inputs so a fold can rebuild an identical
        view after appending the summary event.
        """

        return build_model_view(
            spec=spec,
            catalog=self._catalog,
            ledger=self._readonly,
            debt=tuple(self._debt),
            budget=spec.budget,
            phase=self._phase,
            active_step=self._active_step,
            steps=self._plan_steps,
            step_verdicts=self._active_step_verdicts(),
            obligations_status=self._obligations_status(),
            tokens_used=self._usage.total,
            extra_constraints=self._steering.extra_constraints(),
            superseded=self._steering.superseded(),
            strategy_hint=self._steering.strategy_hint(),
            notes=tuple(self._loop_notes),
            boundary=self._boundary_note(),
            may_compact=self._compact_arm,
            session_history=self._session_history(spec),
            session_tasks=self._session_tasks(spec),
            closed_steps=tuple(sorted(self._closed_steps)),
            last_closed_step=self._last_closed_step,
            last_closed_verdicts=self._last_closed_verdicts,
        )

    def _session_tasks(self, spec: TaskSpec) -> tuple[Any, ...]:
        """Earlier tasks of this session, structured, newest first (doc §3.2).

        The prompt gets a bounded answer excerpt so a follow-up has a referent;
        the full record stays in the ledger and is read on demand with
        ``get_state what="task" task_id="<id>"``.  Cached once per runtime --
        the set is fixed for this task even as the working set grows.

        A workspace filter keeps one project's history out of another's: the
        REPL's ledger directory is shared by every project the user opens.
        """

        if self._session_tasks_cache is None:
            from xenon.kernel.session_history import recent_tasks

            self._session_tasks_cache = recent_tasks(
                getattr(self._ledger, "path", None),
                workspace=str(getattr(spec, "workspace", "") or ""),
                session_id=str(getattr(spec, "session_id", "") or ""),
            )
        return self._session_tasks_cache

    def _session_history(self, spec: TaskSpec) -> tuple[str, ...]:
        """Earlier tasks of this session, one clipped line each (newest first)."""

        if self._session_history_cache is None:
            from xenon.kernel.session_history import record_line

            self._session_history_cache = tuple(
                record_line(record) for record in self._session_tasks(spec)
            )
        return self._session_history_cache

    #: Folded events already narrated by a CONTEXT_SUMMARY.  Only events
    #: beyond this point are sent to the summarizer, so a long task pays one
    #: summary per *new* fold region instead of re-summarising the whole
    #: dropped set every round (which grew the prompt quadratically).
    _summarized_up_to = 0
    #: Cap on how many folded items one narrative call receives.
    _SUMMARY_FOLDED_LIMIT = 80

    def _record_fold(self, view: ModelView, spec: TaskSpec) -> ModelView:
        """Record a fold and, when a provider exists, its LLM narrative.

        Two facts land in the ledger, both at the tail so the ``system +
        tools`` prefix cache is untouched:

        * ``CONTEXT_COMPACTED`` — the deterministic marker (seqs/count);
        * ``CONTEXT_SUMMARY`` — the model-generated continuation narrative.

        The deterministic digest is already the view's fact backbone, so the
        narrative can only compress, never replace it.  The marker is recorded
        from the view that is actually handed to the model (after any rebuild
        caused by appending the narrative), so the ledger's "what the model
        saw folded" is not a projection that differs from the request.
        """

        compacted = tuple(getattr(view, "compacted", ()) or ())
        if not compacted:
            return view

        pending = [
            item
            for item in (getattr(view, "folded_items", ()) or ())
            if int(item.get("seq") or 0) > self._summarized_up_to
            and str(item.get("kind") or "")
            not in {"context_summary", "context_compacted"}
        ]
        final = view
        if pending and self._summary_provider is not None:
            # One call narrates at most this many folded items.  The watermark
            # advances only over what was actually sent: advancing past the
            # rest left the oldest items of a >limit fold permanently
            # un-narrated while the ledger claimed they were summarised.
            window = pending[-self._SUMMARY_FOLDED_LIMIT:]
            narrative = self._summarize_fold(window, spec)
            # Advance the boundary even when the provider returned nothing:
            # re-asking for the same events every round would cost one model
            # call per round for an answer that already failed once.
            self._summarized_up_to = max(
                int(item.get("seq") or 0) for item in window
            )
            if narrative:
                model_id = ""
                config = getattr(self._summary_provider, "config", None)
                if config is not None:
                    model_id = str(getattr(config, "model_id", "") or "")
                self._append(
                    EventKind.CONTEXT_SUMMARY,
                    EventSource.RUNTIME,
                    {
                        "seqs": [int(item.get("seq") or 0) for item in window],
                        "count": len(window),
                        "model": model_id,
                        "summary": narrative,
                    },
                )
                # Fold once for the narrative rebuild: the arm is spent this
                # round either way, and a deterministic (budget-only) rebuild
                # cannot loop because the signature check below pins it.  A
                # rebuild that no longer folds (small ledger) keeps the
                # original view so the marker still describes what was folded.
                self._compact_arm = False
                rebuilt = self._view_for(spec)
                if getattr(rebuilt, "compacted", ()):
                    final = rebuilt

        final_compacted = tuple(getattr(final, "compacted", ()) or ()) or compacted
        signature = (
            f"{final_compacted[0]}:{final_compacted[-1]}:{len(final_compacted)}"
        )
        if signature != self._compaction_signature:
            self._compaction_signature = signature
            self._append(
                EventKind.CONTEXT_COMPACTED,
                EventSource.RUNTIME,
                {
                    "seqs": list(final_compacted),
                    "count": len(final_compacted),
                    "input_seq": getattr(final, "input_seq", 0),
                },
            )
        return final

    def _summarize_fold(self, folded: Any, spec: TaskSpec) -> str:
        try:
            return str(
                self._summary_provider.summarize(
                    objective=spec.user_objective or spec.objective,
                    seqs=[int(item.get("seq") or 0) for item in folded],
                    folded=tuple(folded),
                )
                or ""
            )
        except Exception:  # noqa: BLE001 — the narrative is advisory
            return ""

    def _check_limits(self) -> TaskResult | None:
        if self._cancelled:
            self._stop_signal = "cancelled"
            self._transition(TaskPhase.ABORTED, "cancelled")
            self._record_interrupt("cancelled")
            return self._result(
                accepted=False, evidence=EvidenceStatus.UNVERIFIED
            )
        if self._spec is None:
            return None
        if (
            self._spec.budget.max_steps is not None
            and self._steps >= self._spec.budget.max_steps
        ):
            self._stop_signal = "step_budget"
            # Same shape as the token budget below: a blocked run must say why
            # in the ledger.  This branch used to transition without writing a
            # decision, so "step budget exhausted" existed only in the result
            # object and never in the record (#414).
            return self._budget_block(
                "step budget exhausted", ("step_budget",), signal="step_budget"
            )
        limit = self._spec.budget.max_tokens
        if limit and self._usage.total >= int(limit):
            self._stop_signal = "token_budget"
            self._transition(
                TaskPhase.BLOCKED,
                "token budget exhausted",
                extra={"cause": "budget_exhausted"},
            )
            self._append(
                EventKind.POLICY_DECISION,
                EventSource.RUNTIME,
                {
                    "kind": PolicyDecisionKind.VETO.value,
                    "reason": "token budget exhausted",
                    "scope": ["token_budget"],
                    "used": self._usage.total,
                    "limit": int(limit),
                },
            )
            return self._result(
                accepted=False, evidence=EvidenceStatus.UNVERIFIED
            )
        if self._deadline is not None and time.time() > self._deadline:
            # Stays RUNNING: the round ended, the task may not have.  The
            # outer loop transitions BLOCKED only when no round remains.
            return self._budget_block(
                "time budget exhausted", ("time_budget",), signal="time_budget"
            )
        if self._stalled():
            return self._budget_block(
                self._stall_reason(), ("stall",), signal="stalled"
            )
        return None

    def _stalled(self) -> bool:
        """Time is the gentle brake; steps are the crude one.

        A long task that keeps learning new facts must not be stopped, so this
        only counts *unproductive* time: the clock resets whenever the loop
        detector sees a new fact.  ``max_stall_seconds=None`` disables it.
        """

        if self._spec is None:
            return False
        limit = self._spec.budget.max_stall_seconds
        if limit is None or limit <= 0:
            return False
        return (self._clock() - self._last_progress_at) > float(limit)

    def _stall_reason(self) -> str:
        assert self._spec is not None
        limit = float(self._spec.budget.max_stall_seconds or 0.0)
        diagnosis = self._stuck.diagnosis
        base = f"stalled: {limit:.0f}s without new information"
        return f"{base} [{diagnosis}]" if diagnosis else base

    # ── results and persistence ────────────────────────────────────────

    def _result(
        self,
        *,
        accepted: bool,
        evidence: EvidenceStatus,
        answer: str = "",
        claims: Sequence[Claim] = (),
        resolutions: Sequence[Resolution] = (),
        finalize_sha: str | None = None,
    ) -> TaskResult:
        assert self._spec is not None
        return TaskResult(
            task_id=self._spec.task_id,
            accepted=accepted,
            phase=self._phase,
            answer=answer,
            claims=tuple(claims),
            resolutions=tuple(resolutions),
            verdicts=tuple(self._verdicts),
            debt=tuple(self._debt),
            finalize_sha=finalize_sha,
            evidence_status=evidence,
            stop_signal=self._stop_signal,
            metrics={
                "steps": float(self._total_steps + self._steps),
                "tool_calls": float(self._tool_calls),
                "events": float(self._ledger.watermark()),
                "repair_attempts": float(sum(self._repair_attempts.values())),
                "replans": float(self._replans),
                "plan_rounds": float(self._plan_rounds),
                "audit_rounds": float(self._audit_rounds),
                # Refusals are a *protocol* signal: one is normal, a pile of
                # them means the catalog and the model disagree about how to
                # call things (#417).
                "refusals": float(sum(self._refusals.values())),
            },
        )

    def _evidence_verdicts(self, checks: Sequence[Verdict]) -> tuple[Verdict, ...]:
        """Every verdict that speaks to this run's evidence.

        The finish claim's checks are not the whole picture: a plan can be
        carried entirely by the per-step V1 verdicts with no claim at all.
        Reading only `checks` meant a run with real, fact-bound steps and an
        empty claim list was labelled from an empty set.
        """

        latest = _latest_verdict_map(self._verdicts)
        # The delivery gate is not evidence.  It settles whether the commit
        # could be created, not whether the work is true; its satisfied verdict
        # carries no fact id by design.  Leaving it in the set downgraded every
        # finalizer-backed delivery to "partial", even when every step was
        # bound to a real fact (observed end-to-end on a fully green task).
        latest.pop(_FINALIZER_OBLIGATION, None)
        return tuple(latest.values()) or tuple(checks)

    def _evidence_status(self, checks: Sequence[Verdict]) -> EvidenceStatus:
        assert self._spec is not None
        if self._spec.mode is TaskMode.CHAT:
            return EvidenceStatus.UNVERIFIED
        # A claim the facts actively refuse is different from a gap: the answer
        # asserts something untrue, rather than being incomplete.
        if self._contradicted_claims():
            return EvidenceStatus.CONTRADICTED
        if self._debt:
            return EvidenceStatus.PARTIAL
        # V0 only proves a tool ran. A flat lookup additionally binds the
        # exact delivered value to a single, complete, successful read.
        if (
            "permission:read_only" in self._spec.constraints
            and lookup_request(self._spec.objective, self._spec.user_objective)
            and all(
                v.stage is VerificationStage.V0
                and v.status is VerdictStatus.SATISFIED
                and not v.from_proposal
                for v in checks
            )
            and answer_fact(latest_run_events(self._ledger.read()), self._last_answer)
        ):
            return EvidenceStatus.VERIFIED
        # Evidence comes from every verdict this run recorded, not only the
        # finish claim's: a run whose only confirmation is "the model said
        # done" has not established anything, while one where each step
        # resolved against real facts has.  An empty set must never count as
        # satisfied — zero coverage is not full coverage.
        if checks and all(
            item.status is VerdictStatus.SATISFIED
            and item.fact_ids
            and not getattr(item, "from_proposal", False)
            for item in checks
        ):
            return EvidenceStatus.VERIFIED
        return EvidenceStatus.PARTIAL

    def _contradicted_claims(self) -> tuple[str, ...]:
        """Claims this run asserted that the ledger could not bind."""

        ledger = getattr(self, "_ledger", None)
        if ledger is None:
            return ()
        unresolved = [
            event for event in ledger.read(EventKind.CLAIM_RESOLVED)
            if event.seq > self._run_start_seq and event.payload.get("status") == "unresolved"
            and event.payload.get("claim_id")
        ]
        if not unresolved:
            return ()
        recovered = recovered_tests(tuple(e for e in ledger.read() if e.seq > self._run_start_seq))
        return tuple(
            str(event.payload["claim_id"]) for event in unresolved if event.seq not in recovered
        )

    def _current_step_id(self) -> str | None:
        if self._active_step is None:
            return None
        return str(self._active_step.id)

    def _record_attempts(
        self, verdicts: Sequence[Verdict]
    ) -> tuple[str, ...]:
        latest = _latest_verdict_map(verdicts)
        exhausted: list[str] = []
        for obligation_id, verdict in latest.items():
            if verdict.status is VerdictStatus.SATISFIED:
                continue
            count = self._repair_attempts.get(obligation_id, 0) + 1
            self._repair_attempts[obligation_id] = count
            if count > self._max_repairs():
                exhausted.append(obligation_id)
        for index, debt in enumerate(self._debt):
            oid = debt.obligation.id
            if oid in latest and latest[oid].status is not VerdictStatus.SATISFIED:
                self._debt[index] = replace(debt, attempts=self._repair_attempts[oid])
        return tuple(exhausted)

    def _max_repairs(self) -> int:
        if self._spec is None:
            return 0
        return self._spec.budget.max_repair_attempts

    def _max_replans(self) -> int:
        if self._spec is None:
            return 0
        return self._spec.budget.max_replans

    def _max_audit_rounds(self) -> int:
        if self._spec is None:
            return 0
        return max(0, self._spec.budget.max_audit_rounds)

    def _max_plan_rounds(self) -> int:
        if self._spec is None:
            return 1
        return max(1, int(self._spec.budget.max_plan_rounds))

    def _budget_block(
        self, reason: str, scope: Sequence[str] = (), *, signal: str = ""
    ) -> TaskResult:
        # Why the round ended rides on one field the outer loop classifies on.
        # ``step_budget`` is retryable; the other blocks (loop, audit, tool
        # failure) keep whatever signal they brought or "" — never retried.
        self._stop_signal = signal or self._stop_signal or "blocked"
        # Attach the loop detector's diagnosis so "step budget exhausted" says
        # what the run was actually doing.  The budget still decides the stop;
        # the detector only explains it.
        diagnosis = self._stuck.diagnosis
        if diagnosis and diagnosis not in reason:
            reason = f"{reason} [{diagnosis}]"
        # Since #414 a detected loop no longer blocks the run by itself; it
        # closes the tools and asks for an answer.  If the budget is what
        # finally stops the run, the loop is still the explanation the
        # operator needs, so carry the last teaching note with it.
        if self._forced_finish and self._loop_notes:
            note = self._loop_notes[-1]
            if "loop" not in reason.lower():
                reason = f"{reason} [loop: {note[:200]}]"
        payload: dict[str, Any] = {
            "kind": PolicyDecisionKind.VETO.value,
            "reason": reason,
            "scope": list(scope),
        }
        if signal:
            payload["signal"] = signal
        self._append(
            EventKind.POLICY_DECISION,
            EventSource.GATE,
            payload,
        )
        # A retryable budget exit keeps the task RUNNING — the round stopped,
        # the task did not.  BLOCKED is a terminal phase (no outgoing edges
        # by invariant); only the outer loop may enter it, once no round
        # remains or the block is something a retry cannot fix.
        if signal not in self._RETRYABLE_SIGNALS:
            self._transition(TaskPhase.BLOCKED, reason)
        return self._result(
            accepted=False, evidence=EvidenceStatus.UNVERIFIED
        )

    def _on_loop_signal(
        self,
        kind: str,
        detail: str,
        tool: str,
        reason: str,
        signal: Any = None,
    ) -> TaskResult | None:
        """Teach the model once, then kill the run (#369).

        Every hit writes ``LOOP_DETECTED`` with the structured facts (kind,
        detail, tool) so the ledger can answer "what was the loop doing".  The
        first ``max_loop_corrections`` hits for *this signal* instead inject a
        diagnosis into the next view's ``Notes`` and let the model take a
        corrective turn — evidence, approval and delivery rules are untouched.
        A repeat of the same signal after teaching kills the run with the
        correction count in the reason, so teaching can never become an
        infinite retry.  ``max_loop_corrections=0`` restores the pre-#369
        behaviour exactly.

        Returns ``None`` when the model may continue, or the blocking result.
        """

        # Identity of the loop is kind + window, not the detail text: the
        # detail embeds a counter ("4 times") that would make every hit look
        # like a fresh signal and teaching would never end.
        window = tuple(sorted(signal.window)) if signal is not None else ()
        key = hashlib.sha256(
            f"{kind}|{window}".encode("utf-8")
        ).hexdigest()[:16]
        attempts = self._loop_taught.get(key, 0)
        max_corrections = (
            self._spec.max_loop_corrections
            if self._spec is not None
            else 1
        )
        self._append(
            EventKind.LOOP_DETECTED,
            EventSource.GATE,
            {
                "kind": kind,
                "detail": detail,
                "tool": tool,
                "reason": reason,
                "correction_attempt": attempts,
            },
            step_id=self._current_step_id(),
        )
        self._propose_lesson(
            "loop_detected",
            {"signal": kind, "reason": reason},
        )
        if attempts >= max_corrections:
            # Taught already (or max_loop_corrections=0): same signal again
            # means the model did not change its approach.  The reason states
            # how many corrective turns were offered, per the acceptance.
            if attempts:
                suffix = (
                    f"after {attempts} correction attempt"
                    + ("s" if attempts != 1 else "")
                )
                reason = f"{reason} {suffix}"
            if self._forced_finish:
                # The tools are already closed; the *call gate* decides whether
                # this particular action gets the one allowance (#414).  A
                # second block here would veto the call the gate just allowed.
                return None
            if self._ok_receipts:
                # The run already did real work: killing it here returned
                # "任务未交付" after twelve successful tool calls and threw the
                # evidence away (#407).  Stop the tools, ask for an answer.
                self._forced_finish = True
                # #414: closing the tools once is a remedy, not a sentence.
                # If the wrap-up genuinely needs one more call, allow exactly
                # one — recorded — instead of blocking the agent's own answer.
                self._forced_finish_allowance = 1
                self._append(
                    EventKind.CONTROL_DECISION,
                    EventSource.GATE,
                    {
                        "decision": "force_finish",
                        "reason": reason,
                        "scope": ["loop", tool],
                        "receipts": self._ok_receipts,
                    },
                    step_id=self._current_step_id(),
                )
                self._loop_notes.append(
                    f"Tools are now closed ({reason}). You have "
                    f"{self._ok_receipts} successful receipt(s) in this run: "
                    "answer with what they support and submit `finish`. Do not "
                    "call another tool; unsupported statements will be "
                    "reported as unverified, not silently accepted."
                )
                del self._loop_notes[:-5]
                return _SKIP_ACTION
            return self._budget_block(reason, ("loop", tool), signal=kind)
        self._loop_taught[key] = attempts + 1
        # Name the symptom *and* the next move.  "Change the approach" left a
        # real run re-reading the same two files seven times: it knew it was
        # repeating, but not what to do instead.  The prescription is derived
        # from the signal's own kind and tool, so it stays replay-safe.
        from xenon.kernel.loop_advice import advice_for_loop

        prescription = advice_for_loop(
            {"kind": kind, "tool": tool, "detail": detail}
        )
        note = (
            f"Loop detected ({kind}, attempt {attempts + 1}/"
            f"{max_corrections}): {detail}."
        )
        if prescription:
            note = f"{note} {prescription}"
        else:
            note = f"{note} Change the approach."
        self._loop_notes.append(note)
        # The Notes section must stay bounded: a run that keeps changing walls
        # could otherwise accumulate one note per step and blow the prompt.
        # Only the most recent notes survive; the ledger keeps the full chain.
        del self._loop_notes[:-5]
        return None

    def _sync_debt(self, verdicts: Sequence[Verdict]) -> None:
        latest = _latest_verdict_map(verdicts)
        if not latest:
            return
        remaining: list[Debt] = []
        # Consume existing gaps first. Only unmatched verdicts can open debt.
        for debt in self._debt:
            verdict = latest.pop(debt.obligation.id, None)
            if verdict is not None and verdict.status is VerdictStatus.SATISFIED:
                self._append(
                    EventKind.DEBT_CLOSED,
                    EventSource.GATE,
                    {
                        "obligation_id": debt.obligation.id,
                        "reason": "verified by a later fact",
                        "stage": verdict.stage.value,
                    },
                    step_id=self._current_step_id(),
                )
                continue
            if verdict is not None:
                # A re-audit produced a fresh, still-unmet verdict for an
                # already-open debt.  Refresh the debt's *current* state from
                # that verdict.  A carried-forward debt must report why it
                # still blocks now ("receipt status: failed"), not the
                # provenance marker "carried from an earlier plan round" that
                # says where the debt came from instead of why it is unmet.
                # (#462: six deterministically failing tests were delivered as
                # "carried from an earlier plan round", hiding a real failure.)
                debt = replace(
                    debt,
                    reason=verdict.reason or verdict.status.value,
                    acceptable=verdict.status is not VerdictStatus.VIOLATED,
                )
            remaining.append(debt)
        self._debt = remaining

        for obligation_id, verdict in latest.items():
            if verdict.status is VerdictStatus.SATISFIED:
                continue
            obligation = self._find_obligation(obligation_id)
            if obligation is None and verdict.stage is VerificationStage.V0:
                # An exploratory failure stays on the ledger without creating debt.
                continue
            if obligation is None:
                obligation = Obligation(
                    id=obligation_id,
                    kind=PropositionKind.REQUIREMENT_MET,
                    source=ObligationSource.USER,
                    required=True,
                    since_seq=self._run_start_seq,
                )
            acceptable = verdict.status is not VerdictStatus.VIOLATED
            debt = Debt(
                obligation=obligation,
                reason=verdict.reason or verdict.status.value,
                attempts=self._repair_attempts.get(obligation_id, 0),
                acceptable=acceptable,
                user_accepted=bool(self._accept_debt) and acceptable,
            )
            self._debt.append(debt)
            if debt.user_accepted:
                self._append(
                    EventKind.DEBT_ACCEPTED,
                    EventSource.USER,
                    {
                        "obligation_id": obligation_id,
                        "reason": (
                            "operator opted in to deliver with an unverified gap"
                        ),
                        "accepted_by": "user",
                        "obligation_kind": obligation.kind.value,
                    },
                    step_id=self._current_step_id(),
                )
            self._append(
                EventKind.DEBT_OPENED,
                EventSource.GATE,
                {
                    "obligation_id": obligation_id,
                    "kind": obligation.kind.value,
                    "target": obligation.target,
                    "reason": debt.reason,
                    "stage": verdict.stage.value,
                    "attempts": debt.attempts,
                },
                step_id=self._current_step_id(),
            )
            # Self-evolution (design/self-evolution.md, slice 2): a debt the
            # harness itself opened is a lesson source.  The proposal is
            # written here, visible in this task's ledger; storage and
            # application are later slices.
            self._propose_lesson(
                "debt_opened",
                {
                    "kind": obligation.kind.value,
                    "target": obligation.target,
                    "reason": debt.reason,
                },
            )
        # Debt is part of the obligation set (`_audit_obligations` merges it),
        # so opening or closing one changes what coverage has to answer for.
        # A stale index here does not answer "wrong" -- it answers "nothing to
        # do", which is the failure this whole cache exists to prevent.
        self._obligation_signature = None

    def tool_subjects(self) -> frozenset[str]:
        """Capability and tool names this task can actually reach.

        The harness uses this to decide whether a lesson concerns a task at
        all: a lesson about ``shell`` is irrelevant to a catalog that cannot
        bind shell.  Subjects are code-owned names, never model prose.
        """

        names: set[str] = set()
        for spec in self._catalog.specs():
            names.add(spec.name)
            names.update(item.value for item in spec.capabilities)
        return frozenset(names)

    def _propose_lesson(self, event_kind: str, payload: dict[str, Any]) -> None:
        """Write a LESSON_PROPOSED event from a harness-judged failure (slice 2).

        The proposal is a deterministic template over the payload; it never
        invents a reason and never uses the model's prose.  Best-effort: a
        broken proposer must not fail the task.
        """

        try:
            from xenon.kernel.lesson_proposer import propose_lesson

            proposal = propose_lesson(
                event_kind,
                payload,
                source_task=(
                    self._spec.task_id if self._spec is not None else ""
                ),
            )
        except Exception:  # noqa: BLE001 — telemetry never fails a task
            return
        if proposal is None:
            return
        self._append(
            EventKind.LESSON_PROPOSED,
            EventSource.GATE,
            {
                "kind": proposal.kind,
                "trigger_event": proposal.trigger_event,
                "fingerprint": proposal.fingerprint,
                "action_text": proposal.action_text,
                "counterfactual": proposal.counterfactual,
                "source_task": proposal.source_task,
                # The structural family travels with the proposal so the
                # stored lesson can be matched to a later task without
                # re-deriving it from an event that no longer exists.
                "shape": getattr(proposal, "shape", ""),
            },
        )

    def _find_obligation(self, obligation_id: str) -> Obligation | None:
        if self._spec is not None:
            for obligation in self._spec.obligations:
                if obligation.id == obligation_id:
                    return self._baseline_obligation(obligation)
        for step in self._plan_steps:
            for obligation in step.expects:
                if obligation.id == obligation_id:
                    return self._baseline_obligation(obligation)
        return None

    def _has_workspace_evidence(self) -> bool:
        """Did a recorded probe answer a declared "no stray changes" obligation?

        A verification-only task ("confirm the worktree is clean") runs no
        tool, so the "at least one successful receipt" rule would block it even
        though the harness has exactly the evidence the task asked for.  The
        probe only counts when the task actually declared that obligation —
        otherwise it would weaken the rule for ordinary tasks.
        """

        if not self._probed_signature:
            return False
        declared = list(getattr(self._spec, "obligations", ()) or ())
        for step in self._plan_steps:
            declared.extend(step.expects)
        return any(
            obligation.kind is PropositionKind.NO_STRAY_CHANGES
            for obligation in declared
        )

    def _has_successful_receipt(self) -> bool:
        for event in self._ledger.read(EventKind.TOOL_RECEIPT):
            if event.seq <= self._run_start_seq:
                continue
            payload = event.payload.get("receipt")
            if isinstance(payload, dict) and payload.get("status") == "ok":
                return True
        return False

    def _answered_without_actions(self) -> bool:
        """The plan came back empty and the model still answered.

        Only an explicit empty plan means "this task needs no tool".  A run
        that proposed steps but executed nothing is a failed delivery and must
        stay one; the difference is recorded, not inferred from the answer.
        """

        if any(
            event.seq > self._run_start_seq
            for event in self._ledger.read(EventKind.TOOL_RECEIPT)
        ):
            return False
        if not self._last_answer.strip():
            return False
        proposed = [
            event
            for event in self._ledger.read(EventKind.PLAN_PROPOSED)
            if event.seq > self._run_start_seq
        ]
        if not proposed:
            return False
        # Empty, or reasoning-only: both are the planner saying "no tool work".
        # A step may still carry a capability (models like to attach `read`
        # with no target); what matters is that it declares nothing to change
        # and expects nothing to be proven.
        for event in proposed:
            for step in (event.payload.get("plan") or {}).get("steps") or []:
                if str(step.get("kind") or "") not in {"think", ""}:
                    return False
                if step.get("expects"):
                    return False
        return True

    def _baseline_claim(self, claim: Claim) -> Claim:
        if claim.since_seq:
            return claim
        return Claim(
            id=claim.id,
            kind=claim.kind,
            target=claim.target,
            expect=dict(claim.expect),
            source=claim.source,
            since_seq=self._run_start_seq,
        )

    def _last_commit_sha(self) -> str | None:
        for event in reversed(self._ledger.read(EventKind.TOOL_RECEIPT)):
            if event.seq <= self._run_start_seq:
                continue
            payload = event.payload.get("receipt")
            if not isinstance(payload, dict):
                continue
            receipt = receipt_from_payload(payload)
            for effect in receipt.effects:
                if isinstance(effect, VcsCommit):
                    return effect.sha
        return None

    def _append(
        self,
        kind: EventKind,
        source: EventSource,
        payload: dict[str, Any],
        *,
        step_id: str | None = None,
    ) -> Any:
        event = self._ledger.append(
            kind, source, payload, step_id=step_id
        )
        if self._sink is not None:
            try:
                self._sink.emit(event)
            except Exception:  # noqa: BLE001 — UI failure must not corrupt state
                logger.warning("event sink failed", exc_info=True)
        return event

    def _transition(
        self,
        target: TaskPhase,
        reason: str = "",
        extra: Mapping[str, Any] | None = None,
    ) -> None:
        source = self._phase
        if source is target:
            # Re-stating the current phase is redundant, not illegal.  Raising
            # here turned a harmless no-op into a crash of the whole run
            # (observed on a real run: ``running -> running`` after a released
            # step that had no violation to repair).
            return
        assert_transition(source, target)
        payload: dict[str, Any] = {
            "from": source.value,
            "to": target.value,
            "reason": reason,
        }
        if extra:
            # Machine-readable facts stay fields, not prose: a reader that has
            # to re-parse a sentence to learn "was this retryable?" is one
            # wording change away from being wrong.
            payload.update(dict(extra))
        self._append(
            EventKind.STATE_TRANSITION,
            EventSource.RUNTIME,
            payload,
        )
        self._phase = target

    def _record_interrupt(self, reason: str) -> None:
        """Record a resumable interruption as a first-class fact.

        An interruption (operator cancel or a crashed run) is not a failure
        and not a budget block; it is the one terminal state the next turn may
        resume from.  ``resumable`` is a machine field, not prose, so a reader
        never has to re-parse a sentence to learn "can I continue?".
        """
        self._append(
            EventKind.INTERRUPT,
            EventSource.RUNTIME,
            {"reason": reason, "resumable": True},
        )

    @staticmethod
    def _compute_deadline(spec: TaskSpec) -> float | None:
        if spec.deadline is not None:
            return spec.deadline
        if spec.budget.max_wall_seconds is not None:
            return time.time() + spec.budget.max_wall_seconds
        return None


def _readonly_view(ledger: Ledger) -> Any:
    """Prefer the concrete read-only wrapper; tests may pass a fake ledger."""

    try:
        from xenon.ledger.store import ReadOnlyLedger
    except ImportError:  # pragma: no cover — ledger is part of the package
        return ledger
    return ReadOnlyLedger(ledger)  # type: ignore[arg-type]


def _is_commit_step(step: StepContract) -> bool:
    return step.kind is StepKind.COMMIT or any(
        item.kind is PropositionKind.COMMIT_CREATED
        for item in step.expects
    )


def _assert_acyclic(steps: Sequence[StepContract]) -> None:
    resolved: set[int] = set()
    pending = list(steps)
    while pending:
        ready = [
            step
            for step in pending
            if all(item in resolved for item in step.depends_on)
        ]
        if not ready:
            raise ValueError("plan dependencies contain a cycle")
        for step in ready:
            resolved.add(step.id)
            pending.remove(step)


def _actionable_plan_gaps(
    decision: ControlDecision,
    latest: Mapping[str, Verdict],
    debt: Sequence[Debt],
) -> list[str]:
    """Retry explicit violations only. Missing evidence alone cannot justify a retry.

    The controller can narrow the repair scope. Fall back to outstanding debt
    only when it names no obligations, preserving the original feedback order.
    """
    if decision.kind not in (ControlDecisionKind.BLOCK, ControlDecisionKind.ABSTAIN):
        return []
    gaps = decision.obligation_ids or tuple(item.obligation.id for item in debt)
    return [
        gap
        for gap in gaps
        if gap in latest and latest[gap].status is VerdictStatus.VIOLATED
    ]


def _latest_verdict_map(
    verdicts: Sequence[Verdict],
) -> dict[str, Verdict]:
    """One verdict per obligation; later verdicts replace earlier ones."""

    latest: dict[str, Verdict] = {}
    for verdict in verdicts:
        latest[verdict.obligation_id] = verdict
    return latest


def _latest_verdicts(verdicts: Sequence[Verdict]) -> tuple[Verdict, ...]:
    return tuple(_latest_verdict_map(verdicts).values())
