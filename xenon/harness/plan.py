"""Plan-file parsing for the headless harness (#203).

The plan format is deliberately capability-based: a plan never names a tool.
Steps carry ``kind`` + ``intent`` + ``expects``; the catalog binds the intent to
a concrete tool at execution time.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from xenon.kernel.contracts import (
    Capability,
    Obligation,
    ObligationSource,
    PlanProposal,
    PropositionKind,
    StepContract,
    StepKind,
    ToolIntent,
)
from xenon.kernel.policies import ScopedGrant, grant_targets


class PlanError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class HarnessPlan:
    objective: str
    proposal: PlanProposal


def _mapping(value: Any, where: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise PlanError(f"{where} must be an object")
    return value


def _list(value: Any, where: str) -> list[Any]:
    if not isinstance(value, list):
        raise PlanError(f"{where} must be a list")
    return value


_CAPABILITY_ALIASES = {
    "bash": Capability.SHELL,
    "sh": Capability.SHELL,
    "terminal": Capability.SHELL,
    "run": Capability.SHELL,
    "exec": Capability.SHELL,
    "grep": Capability.SEARCH,
    "glob": Capability.SEARCH,
    "find": Capability.SEARCH,
    "cat": Capability.READ,
    "view": Capability.READ,
    "open": Capability.READ,
    "write": Capability.EDIT,
    "create": Capability.EDIT,
    "patch": Capability.EDIT,
    "apply_patch": Capability.EDIT,
    "test": Capability.VERIFY,
    "pytest": Capability.VERIFY,
    "git": Capability.VCS,
    "commit": Capability.VCS,
    "mcp": Capability.REMOTE,
    "remote_tool": Capability.REMOTE,
}


def _capability(value: Any) -> Capability:
    text = str(value).strip().lower()
    alias = _CAPABILITY_ALIASES.get(text)
    if alias is not None:
        return alias
    try:
        return Capability(text)
    except ValueError as exc:
        raise PlanError(f"unknown capability: {value!r}") from exc


_STEP_KIND_ALIASES = {
    "write": StepKind.EDIT,
    "create": StepKind.EDIT,
    "modify": StepKind.EDIT,
    "read": StepKind.INSPECT,
    "test": StepKind.VERIFY,
    "run": StepKind.EXECUTE,
}


def _step_kind(value: Any) -> StepKind:
    raw = str(value)
    alias = _STEP_KIND_ALIASES.get(raw.lower())
    if alias is not None:
        return alias
    try:
        return StepKind(raw)
    except ValueError as exc:
        raise PlanError(f"unknown step kind: {value!r}") from exc


_PROPOSITION_ALIASES = {
    "file_exists": PropositionKind.FILE_CREATED,
    "file_written": PropositionKind.FILE_CHANGED,
    "file_content_matches": PropositionKind.FILE_CHANGED,
    "content_matches": PropositionKind.FILE_CHANGED,
    "tests_passed": PropositionKind.TEST_PASSED,
    "test_run": PropositionKind.TEST_PASSED,
}


def _proposition(value: Any) -> PropositionKind:
    raw = str(value)
    alias = _PROPOSITION_ALIASES.get(raw.lower())
    if alias is not None:
        return alias
    try:
        return PropositionKind(raw)
    except ValueError as exc:
        raise PlanError(f"unknown expectation kind: {value!r}") from exc


def _expectation(value: Any, where: str) -> Obligation:
    data = _mapping(value, where)
    identifier = str(data.get("id") or "")
    if not identifier:
        raise PlanError(f"{where}.id is required")
    target = str(data.get("target") or "")
    expect = data.get("expect") or {}
    if not isinstance(expect, Mapping):
        raise PlanError(f"{where}.expect must be an object")
    return Obligation(
        id=identifier,
        kind=_proposition(data.get("kind")),
        target=target,
        expect=dict(expect),
        source=ObligationSource.PLAN,
    )


def _step(value: Any, index: int) -> StepContract:
    data = _mapping(value, f"steps[{index}]")
    identifier = data.get("id")
    if not isinstance(identifier, int):
        raise PlanError(f"steps[{index}].id must be an integer")
    targets = tuple(str(item) for item in _list(data.get("targets") or [], f"steps[{index}].targets"))
    capability = data.get("capability")
    intent = None
    if capability is not None:
        params = data.get("params") or {}
        if not isinstance(params, Mapping):
            raise PlanError(f"steps[{index}].params must be an object")
        intent = ToolIntent(
            capability=_capability(capability),
            params=dict(params),
            targets=targets,
            prefer=data.get("prefer"),
        )
    expects = tuple(
        _expectation(item, f"steps[{index}].expects[{position}]")
        for position, item in enumerate(
            _list(data.get("expects") or [], f"steps[{index}].expects")
        )
    )
    return StepContract(
        id=identifier,
        kind=_step_kind(data.get("kind")),
        intent=intent,
        targets=targets,
        expects=expects,
        depends_on=tuple(
            int(item)
            for item in _list(
                data.get("depends_on") or [],
                f"steps[{index}].depends_on",
            )
        ),
        prefer=data.get("prefer"),
    )


#: Actions the model calls directly, outside any plan.  A plan step is *work*:
#: the runtime binds it to a catalog tool.  Asking for state is a question
#: about the view, so a plan step naming one of these can only fail to bind --
#: a measured run planned ``{"capability":"read","params":{"tool":"get_state"}}``
#: and finished with "I could not get the session history" while the answer sat
#: one direct call away.
_TERMINAL_ACTION_NAMES = frozenset(
    {"get_state", "make_plan", "finish", "think", "ask_user", "abort"}
)


#: The edit capability's payload keys.  ``apply_patch`` (the core EDIT tool)
#: writes whole files via ``files`` and exact replacements via ``edits``.
_EDIT_PAYLOAD_KEYS = ("files", "edits")


def _edit_payload_explicitly_empty(params: Mapping[str, Any]) -> bool:
    """True when the edit payload is *present but empty* (``files: []`` etc.).

    This is deliberately narrower than "no payload": a plan-only phase may omit
    the payload entirely (``params={}``) to defer authoring the content to the
    execution step actor -- that is a legitimate "demoted edit" and must keep
    parsing.  ``files: []`` / ``edits: []`` is different: the planner *claims*
    to have produced the edit but it is empty, so a ``file_changed`` promise on
    that step can never be satisfied by the step itself.
    """

    for key in _EDIT_PAYLOAD_KEYS:
        if key in params and not params.get(key):
            return True
    return False


def _validate_edit_step(step: StepContract) -> None:
    """Reject a ghost edit: an explicitly-empty payload behind a change promise.

    A measured #520 run planned an ``edit`` step whose ``edits`` list was empty
    but which still declared a ``file_changed`` expectation.  The verifier then
    correctly reported "no changed file fact" forever -- nothing was ever
    written under that obligation -- and the run degraded to PARTIAL with a gap
    the model could never close.  The step is self-contradictory: it promises a
    file change while asserting its edit payload is empty.
    """

    intent = step.intent
    if intent is None or intent.capability is not Capability.EDIT:
        return
    promises_change = any(
        obligation.kind in (PropositionKind.FILE_CHANGED, PropositionKind.FILE_CREATED)
        for obligation in step.expects
    )
    if promises_change and _edit_payload_explicitly_empty(intent.params):
        raise PlanError(
            f"steps[{step.id}] promises a file change but its edit payload is "
            "empty (params.files / params.edits)"
        )


def _terminal_action_in(intent: Any) -> str:
    params = getattr(intent, "params", None)
    params = params if isinstance(params, Mapping) else {}
    for key in ("tool", "tool_name", "name"):
        value = params.get(key)
        if isinstance(value, str) and value.strip() in _TERMINAL_ACTION_NAMES:
            return value.strip()
    return ""


def parse_plan(value: Mapping[str, Any]) -> HarnessPlan:
    data = _mapping(value, "plan")
    objective = str(data.get("objective") or "").strip()
    if not objective:
        raise PlanError("plan.objective is required")
    steps = tuple(
        _step(item, index)
        for index, item in enumerate(_list(data.get("steps") or [], "steps"))
    )
    if not steps:
        raise PlanError("plan.steps must not be empty")
    for step in steps:
        name = _terminal_action_in(step.intent)
        if name:
            raise PlanError(
                f"{name} is not a plan step; call it directly and plan only "
                "the work"
            )
        _validate_edit_step(step)
    analysis = str(data.get("analysis") or "")
    return HarnessPlan(
        objective=objective,
        proposal=PlanProposal(steps=steps, analysis=analysis),
    )


__all__ = ["HarnessPlan", "PlanError", "parse_plan"]


#: A plan may authorize *execution* for itself.  It may not authorize writes:
#: `PermissionMode` owns those, and the policy consults a grant **before** the
#: edit fence — a grant for EDIT would therefore be a fence bypass, not a
#: convenience.  REMOTE is excluded for the same reason: a plan that needs the
#: network should make a human say so.
PLAN_GRANT_CAPABILITIES = frozenset(
    {
        Capability.VERIFY,
        Capability.SHELL,
        Capability.VCS,
    }
)


def plan_grants(
    proposal: PlanProposal, *, task_id: str = ""
) -> tuple[ScopedGrant, ...]:
    """Grants a human-authored plan implies, scoped to what it actually names.

    A plan is written by a person and declares `capability` + `params` per step,
    so "may this run execute this command?" was already answered when the file
    was written.  Asking again in a headless run is not a safety feature: nobody
    is there to answer, so the whole thing fails closed and the operator reaches
    for `--permission bypass`, which is *less* safe than this.

    What it is not:

    * not capability-wide — one grant per step, naming that step's targets
      (its command text, its paths). A different command in the same run is
      still refused;
    * not a fence bypass — writes and network are excluded above, and the
      policy checks hard refusals (destructive commands, push) before grants;
    * not persistent — the grants live in the policy for this run only, and the
      authorization itself is on the record as the plan (`plan_proposed` /
      `plan_accepted`), which a replay can read.
    """

    reason = f"plan:{task_id}" if task_id else "plan"
    grants: list[ScopedGrant] = []
    seen: set[tuple[str, str]] = set()
    for step in proposal.steps:
        intent = getattr(step, "intent", None)
        if intent is None:
            # A free-form step lets an actor decide what to run; the plan did
            # not say, so it cannot authorize it.
            continue
        capability = getattr(intent, "capability", None)
        if capability not in PLAN_GRANT_CAPABILITIES:
            continue
        for target in grant_targets(intent):
            key = (capability.value, target)
            if key in seen:
                continue
            seen.add(key)
            grants.append(
                ScopedGrant(capability=capability, target=target, reason=reason)
            )
    return tuple(grants)
