"""Deterministic decision-chain extractor (#370 follow-up, zero LLM).

Compaction folds events away; a model reading the compacted view must still
be able to answer "why did the task end up this way?".  Four kinds of events
carry exactly that answer — plan acceptance, control decisions (including
steering), and debt — so when those events are folded, their *reason* is
kept as ``why`` lines on the digest entry instead of being flattened into
"seq=… elided".

Pure function of the ledger summaries; never a model call, never a guess.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

__all__ = ["decision_lines", "semantic_backstop"]

_PLAN_KINDS = frozenset({"plan_accepted", "plan_updated", "plan_proposed"})
_CONTROL_KINDS = frozenset({"control_decision"})
_DEBT_KINDS = frozenset({"debt_opened"})
#: The current *invariants* a fold must not erase.  These are not "why did the
#: task end up this way" (that is ``decision_lines``); they are the floor the
#: model must still obey/see after the events that carried them are folded:
#: what it may write, what goal it is pursuing, and the baseline the finalizer
#: compares against.
_GOAL_KINDS = frozenset({"plan_accepted", "plan_updated"})


def _clip(value: Any, limit: int) -> str:
    text = str(value or "")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def decision_lines(dropped: Sequence[Mapping[str, Any]]) -> list[str]:
    """One-line 'why' entries for the decision events being folded.

    Each line is a function of the summary item only: same ledger, same
    lines, in ledger order.
    """

    lines: list[str] = []
    for item in dropped:
        kind = str(item.get("kind") or "")
        if kind in _PLAN_KINDS:
            plan = item.get("plan")
            steps = (
                plan.get("steps") if isinstance(plan, Mapping) else ()
            ) or ()
            lines.append(f"{kind}: {len(steps)} step(s)")
        elif kind in _CONTROL_KINDS:
            why = _clip(item.get("reason") or "", 200)
            decision = item.get("decision") or item.get("kind") or "?"
            lines.append(f"control {decision}: " + (why or "no reason recorded"))
        elif kind in _DEBT_KINDS:
            target = _clip(item.get("target") or "", 80)
            why = _clip(item.get("reason") or "", 160)
            debt_kind = item.get("debt_kind") or item.get("kind") or "?"
            lines.append(
                f"debt {debt_kind} {target or '(no target)'}: "
                + (why or "no reason recorded")
            )
    return lines


def _scope_line(scope: Mapping[str, Any]) -> str:
    allows = scope.get("allows_write")
    allowed = scope.get("allowed_paths") or ()
    protected = scope.get("protected_paths") or ()
    parts = [f"write-scope allows_write={allows}"]
    if allowed:
        parts.append("allowed=" + ",".join(map(str, allowed))[:200])
    if protected:
        parts.append("protected=" + ",".join(map(str, protected))[:200])
    return "; ".join(parts)


def semantic_backstop(dropped: Sequence[Mapping[str, Any]]) -> list[str]:
    """Deterministic 'semantic floor' lines for the events being folded.

    The fold keeps *that* a tool ran (``elided_line``) and *why* the task ended
    up this way (``decision_lines``); it must also keep the current invariants
    the model still has to act on — the write-scope, the plan goal, and the
    worktree baseline.  These come only from the folded events, so when the
    source event is still in the working set this adds nothing (the fact is
    already visible).  Pure function of the summaries; zero LLM; latest wins.
    """

    scope: Mapping[str, Any] | None = None
    goal: str | None = None
    head: str | None = None
    baseline_count: int | None = None
    for item in dropped:
        kind = item.get("kind")
        if kind == "intake_recorded":
            candidate = item.get("write_scope")
            if isinstance(candidate, Mapping):
                scope = candidate
        elif kind in _GOAL_KINDS:
            analysis = str((item.get("plan") or {}).get("analysis") or "").strip()
            if analysis:
                goal = analysis
        elif kind == "workspace_probed":
            candidate = item.get("head")
            if isinstance(candidate, str) and candidate:
                head = candidate
            paths = item.get("baseline_paths")
            if isinstance(paths, (list, tuple)):
                baseline_count = len(paths)

    lines: list[str] = []
    # write-scope first: it is the security-critical fact, so it is the one
    # that must survive the tightest budget (the caller trims from the tail).
    if scope is not None:
        lines.append(_scope_line(scope))
    if goal is not None:
        lines.append("plan-goal: " + _clip(goal, 300))
    if head is not None:
        pre = f" pre-existing={baseline_count} path(s)" if baseline_count else ""
        lines.append(f"baseline: head={_clip(head, 40)}{pre}")
    return lines
