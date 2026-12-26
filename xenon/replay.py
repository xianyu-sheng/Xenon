"""Read-only replay of a finished task.

Two questions a ledger should be able to answer without a model:

- **what happened, in order?** (``timeline``)
- **what did it cost and where did it stop?** (``metrics``)

Both are pure folds over events, so the same ledger always produces the same
report — that is the point of an append-only record.  Nothing here writes,
and nothing here reads the workspace: a replay must work after the worktree
has been cleaned up.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterable, Sequence

from xenon.kernel.contracts import PolicyDecisionKind
from xenon.kernel.failure_advice import (
    advice_for_blocked_run,
    advice_for_failure,
    advice_for_run_failure,
)
from xenon.ledger.projections import delivery_record, latest_run_events
from xenon.mcp.checkpoints import MATCH_LINE_CAP

__all__ = [
    "blocking_reason",
    "children_of",
    "render_children",
    "default_ledger_dir",
    "resolve_ledger",
    "timeline",
    "metrics",
    "open_debt_events",
    "why",
    "render_timeline",
    "render_metrics",
    "render_why",
]

# Events worth showing in a timeline; the rest are bookkeeping noise.
_TIMELINE_KINDS = frozenset(
    {
        "content_checkpoint",
        "task_started",
        "intake_recorded",
        "plan_proposed",
        "plan_accepted",
        "plan_approved",
        "plan_rejected",
        "plan_reviewed",
        "step_started",
        "step_closed",
        "step_verified",
        "tool_started",
        "tool_receipt",
        "tool_interrupted",
        "claim_proposed",
        "claim_resolved",
        "debt_opened",
        "debt_closed",
        "audit_reported",
        "policy_decision",
        "control_decision",
        "context_compacted",
        "model_usage",
        "user_input",
        "user_question",
        "user_approval",
        "delivery_attempted",
        "delivered",
        "finalized",
        "state_transition",
    }
)


def default_ledger_dir() -> Path:
    from xenon.ledger.paths import ledger_root

    return ledger_root()


def resolve_ledger(target: str | Path, *, root: Path | None = None) -> Path:
    """Find a ledger from a task id or a path.

    A task id is the common case (``xenon replay <task-id>``); a path lets a
    CI job point at a downloaded artifact.
    """

    candidate = Path(str(target)).expanduser()
    if candidate.is_file():
        return candidate
    directory = (root or default_ledger_dir()).expanduser()
    # REPL turns write under ``<root>/repl``; headless runs use the root.
    # Looking only at the root made ``xenon replay <task-id>`` fail for every
    # interactive ledger, which is the common case.
    candidates = [
        directory / f"{target}.jsonl",
        directory / "repl" / f"{target}.jsonl",
    ]
    for by_id in candidates:
        if by_id.is_file():
            return by_id
    raise FileNotFoundError(
        f"no ledger for {target!r}: looked for {candidate} and "
        + " / ".join(str(item) for item in candidates)
    )


def _started(event: Any) -> dict[str, Any]:
    """The ``task_started`` payload, or ``{}`` for any other event."""

    kind = getattr(getattr(event, "kind", None), "value", "")
    return _payload(event) if kind == "task_started" else {}


def children_of(
    parent_task_id: str,
    *,
    root: Path | None = None,
) -> list[dict[str, Any]]:
    """Every child ledger that names ``parent_task_id`` as its parent.

    The link is recorded in the child's own ``task_started`` event, so the call
    tree is derivable from ledgers alone — no index, no session state, nothing
    to keep in sync.  A child that cannot be read is reported, not skipped: a
    silently missing child would make the tree lie.
    """

    from xenon.ledger.store import read_events

    directory = (root or default_ledger_dir()).expanduser()
    # Default layout keeps children under ``children/``; a caller that points at
    # its own ledger directory may keep them side by side with everything else.
    paths: list[Path] = []
    nested = directory / "children"
    for candidate in (nested, directory):
        if candidate.is_dir():
            paths.extend(sorted(candidate.glob("*.jsonl")))
    if not paths:
        return []
    found: list[dict[str, Any]] = []
    for path in dict.fromkeys(paths):
        try:
            events = read_events(path)
        except Exception as error:  # noqa: BLE001 — an unreadable ledger is data
            found.append(
                {
                    "child_id": path.stem,
                    "parent_task_id": "",
                    "phase": "unreadable",
                    "debt": 0,
                    "tool_calls": 0,
                    "pid": 0,
                    "killed": False,
                    "ledger": str(path),
                    "error": f"{type(error).__name__}: {error}",
                }
            )
            continue
        started = next(
            (payload for payload in map(_started, events) if payload), {}
        )
        if str(started.get("parent_task_id") or "") != parent_task_id:
            continue
        counted = metrics(events)
        phases = [
            str(_payload(event).get("to") or "")
            for event in events
            if getattr(getattr(event, "kind", None), "value", "") == "state_transition"
        ]
        found.append(
            {
                "child_id": str(started.get("task_id") or path.stem),
                "parent_task_id": parent_task_id,
                "batch_id": str(started.get("batch_id") or ""),
                "objective": str(started.get("objective") or "")[:120],
                "phase": phases[-1] if phases else "unknown",
                "debt": len(counted.get("open_debt") or ()),
                "tool_calls": int(counted.get("tool_calls", 0) or 0),
                "tokens": int(counted.get("total_tokens", 0) or 0),
                "pid": 0,
                "killed": False,
                "ledger": str(path),
                "error": "",
            }
        )
    # Attach the seal verdict when the parent ledger sits beside the children.
    # "delivered" and "sealed" are different questions: a child can finish while
    # the parent never verified its chain.
    parent_path = directory / f"{parent_task_id}.jsonl"
    if parent_path.is_file():
        try:
            from xenon.ledger.tree import verify_tree

            _integrity, reports = verify_tree(parent_path)
            states = {report.task_id: report.state for report in reports}
            for row in found:
                row["branch_state"] = states.get(str(row["child_id"]), "unsealed")
        except Exception:  # noqa: BLE001 — enrichment is advisory
            pass
    return found


def render_children(rows: Sequence[dict[str, Any]], *, parent: str = "") -> str:
    """Human-readable tree of one parent's delegated work, grouped by dispatch.

    Grouping is the point of ``batch_id``: three children sent together must not
    look the same as three children sent one at a time.  Rows without a batch
    (older ledgers) are shown under a clearly-labelled group rather than being
    silently merged into one.
    """

    head = f"children of {parent}" if parent else "children"
    if not rows:
        return f"{head}: (none)"
    lines = [f"{head}: {len(rows)}"]
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        groups.setdefault(str(row.get("batch_id") or "(no batch)"), []).append(row)
    for batch, members in groups.items():
        delivered = sum(
            1
            for row in members
            if str(row.get("phase")) == "finalized" and not row.get("error")
        )
        lines.append("")
        lines.append(f"[batch {batch}] {len(members)} child(ren), {delivered} delivered")
        for row in members:
            if row.get("error"):
                lines.append(f"- {row['child_id']}  unreadable: {row['error']}")
                continue
            bits = [
                f"phase={row['phase']}",
                f"tools={row['tool_calls']}",
                f"debt={row['debt']}",
            ]
            if row.get("tokens"):
                bits.append(f"tokens={row['tokens']}")
            if row.get("branch_state"):
                bits.append(f"branch={row['branch_state']}")
            lines.append(f"- {row['child_id']}  {' '.join(bits)}")
            if row.get("objective"):
                lines.append(f"    {row['objective']}")
            lines.append(f"    ledger: {row['ledger']}")
    return chr(10).join(lines)


def _payload(event: Any) -> dict[str, Any]:
    payload = getattr(event, "payload", {})
    return dict(payload) if isinstance(payload, dict) else {}


def _line(event: Any) -> str:
    kind = getattr(getattr(event, "kind", None), "value", "")
    payload = _payload(event)
    if kind == "tool_receipt":
        receipt = payload.get("receipt") or {}
        tool = receipt.get("tool") or "?"
        status = receipt.get("status") or "?"
        return f"{tool} -> {status}"
    if kind == "tool_started":
        return (
            f"{payload.get('tool') or '?'} started "
            f"({payload.get('call_id') or '?'})"
        )
    if kind == "tool_interrupted":
        return (
            f"{payload.get('tool') or '?'} interrupted; "
            f"outcome={payload.get('outcome') or 'unknown'}"
        )
    if kind in {"plan_proposed", "plan_accepted"}:
        plan = payload.get("plan") or {}
        steps = plan.get("steps") or []
        return f"{len(steps)} step(s)"
    if kind == "step_closed":
        return str(payload.get("step_id") or "")
    if kind == "debt_opened":
        return f"{payload.get('obligation_id') or '?'}: {payload.get('reason') or ''}"
    if kind == "debt_closed":
        return str(payload.get("obligation_id") or "")
    if kind == "model_usage":
        return (
            f"{payload.get('total_tokens', 0)} tokens "
            f"(cumulative {payload.get('cumulative_total', 0)})"
        )
    if kind == "context_compacted":
        return f"folded {payload.get('count', 0)} event(s)"
    if kind == "user_input":
        return f"{payload.get('kind') or 'note'}: {str(payload.get('text') or '')[:60]}"
    if kind == "policy_decision":
        return f"{payload.get('kind') or '?'}: {payload.get('reason') or ''}"
    if kind == "control_decision":
        return f"{payload.get('kind') or '?'}: {payload.get('reason') or ''}"
    if kind in {"audit_reported", "delivered", "finalized"}:
        return str(payload.get("evidence_status") or payload.get("commit") or "")
    if kind == "state_transition":
        return f"{payload.get('from')} -> {payload.get('to')}"
    text = payload.get("text") or payload.get("objective") or ""
    return str(text)[:80]


def _checkpoint_line(payload, previous):
    """Link changes to the same declared target without guessing authorship."""
    action = payload["action"]
    op = payload.get("operation")
    parts = [action]
    if op:
        parts.append(f"reported {op['reported_actor']} {op['tool']} #{op['call_id']}")
    if action == "after":
        parts.append(payload.get("reported_outcome") or "unknown")
    if action in ("start", "finish"):
        for i, row in enumerate(payload["files"]):
            name = row.get("python_symbol", f"text#{i}")
            state = {True: "present", False: "absent", None: "unknown"}[row["present"]]
            parts.append(f"{row['target']} {name} {state}")
    for change in payload["changes"]:
        ops = payload.get("interval_operations", [])
        if payload.get("overlap"):
            parts.append("overlap " + " + ".join(o["reported_actor"] for o in ops))
        elif action == "before" or not ops:
            parts.append(
                "prior interval "
                + (ops[0]["reported_actor"] if ops else "unattributed")
            )
        parts.append(f"{change['target']} {change['file_change']}")
        locations = {
            item["claim_index"]: item for item in change.get("match_locations", [])
        }
        for diff in change["text_changes"] + change.get("symbol_changes", []):
            i = diff["claim_index"]
            label = diff.get("symbol", f"text#{i}")
            side = "before" if diff["action"] == "delete" else "after"
            detail = _hit_detail(diff, locations.get(i), side)
            prior = f" (previous change #{previous[i]})" if i in previous else ""
            parts.append(f"{diff['action']} {label}{detail}{prior}")
    return " | ".join(parts)


def _hit_detail(diff, location, side):
    """Net count and hit positions. Two line lists never imply the edited line."""
    detail = ""
    if "count" in diff:
        sign = "+" if diff["action"] == "add" else "-"
        detail = f" net {sign}{diff['count']}"
    if location is not None:
        before = _line_list(location.get("before"))
        after = _line_list(location.get("after"))
        detail += f" hits before {before} -> after {after}"
        if location.get("truncated"):
            detail += f" (truncated at {MATCH_LINE_CAP})"
        return detail
    # Without positions, keep the per-side spans that older records carry.
    spans = [f"{d['start']}-{d['end']}" for d in diff.get(side) or []]
    if spans:
        detail += " lines " + ",".join(spans)
    return detail


def _line_list(lines):
    return "lines " + ",".join(map(str, lines)) if lines else "none"


def timeline(
    events: Iterable[Any], *, include_all: bool = False
) -> list[dict[str, Any]]:
    """Ordered, human-readable account of the run."""

    previous = {}
    rows: list[dict[str, Any]] = []
    for event in events:
        kind = getattr(getattr(event, "kind", None), "value", "")
        if not include_all and kind not in _TIMELINE_KINDS:
            continue
        line = _line(event)
        if kind == "content_checkpoint":
            payload = _payload(event)
            line = _checkpoint_line(payload, previous)
            for change in payload["changes"]:
                for diff in change["text_changes"] + change.get("symbol_changes", []):
                    previous[diff["claim_index"]] = event.seq
        rows.append(
            {
                "seq": int(getattr(event, "seq", 0) or 0),
                "kind": kind,
                "source": getattr(getattr(event, "source", None), "value", ""),
                "step": getattr(event, "step_id", None),
                "line": line,
            }
        )
    return rows


def _observation_key(effect: dict[str, Any]) -> tuple | None:
    """Advisory matches only. Similar pytest invocations can use different environments."""
    kind = effect.get("type")
    if kind == "read" and effect.get("path") and effect.get("content_hash"):
        return kind, str(effect["path"]), str(effect["content_hash"])
    if kind != "test_run" or effect.get("framework") != "pytest":
        return None
    count = effect.get("tests_run")
    if (
        not isinstance(count, int)
        or count <= 0
        or effect.get("exit_code") != 0
        or effect.get("failed")
        or effect.get("errors")
    ):
        return None
    cmd = str(effect.get("command") or "")
    if not re.fullmatch(
        r"(?:pytest|(?:/[\w./-]+/)?python -m pytest)(?: [\w./:-]+)*", cmd
    ):
        return None
    return (
        kind,
        cmd.removeprefix("python -m "),
        str(effect.get("target") or ""),
        count,
        str(effect.get("passed")),
        str(effect.get("skipped")),
    )


def open_debt_events(events: Iterable[Any]) -> list[Any]:
    """Latest outstanding obligation records, in opening order."""
    pending: dict[str | int, Any] = {}
    for index, event in enumerate(events):
        kind = _kind_of(event)
        if kind not in ("debt_opened", "debt_closed"):
            continue
        item = _payload(event)
        key = str(item.get("obligation_id") or "")
        if kind == "debt_opened":
            # Anonymous records cannot safely close or replace each other.
            pending[key or index] = event
        elif key:
            pending.pop(key, None)
    return list(pending.values())


def metrics(events: Sequence[Any]) -> dict[str, Any]:
    """Count work across the ledger and report the latest run's outcome."""

    current = latest_run_events(tuple(events))
    return _metrics(events, open_debt_events(current), run_start=len(events) - len(current))


def _metrics(
    events: Sequence[Any], pending: Sequence[Any], *, run_start: int = 0
) -> dict[str, Any]:
    tokens = 0
    estimated_calls = 0
    model_calls = 0
    seen: dict[tuple, int] = {}
    repeats = []
    reused = 0
    tool_calls = 0
    steps = 0
    compactions = 0
    foldings = 0
    steered = 0
    approvals = 0
    repairs = 0
    replans = 0
    audit_rounds = 0
    debt_closed: list[str] = []
    phase = ""
    reason = ""
    finalize_sha = ""
    evidence = ""
    accepted = False
    first_ts = ""
    last_ts = ""

    for index, event in enumerate(events):
        kind = getattr(getattr(event, "kind", None), "value", "")
        payload = _payload(event)
        ts = str(getattr(event, "ts", "") or "")
        if ts:
            first_ts = first_ts or ts
            last_ts = ts
        if kind == "model_usage":
            model_calls += 1
            tokens += int(payload.get("total_tokens") or 0)
            if payload.get("estimated"):
                estimated_calls += 1
        elif kind == "tool_receipt":
            tool_calls += 1
            receipt = payload.get("receipt")
            effects = receipt.get("effects") if isinstance(receipt, dict) else None
            seq = getattr(event, "seq", 0)
            # Mixed or unknown effects may have changed the workspace.
            if (
                not isinstance(effects, list)
                or len(effects) != 1
                or not isinstance(effects[0], dict)
                or receipt.get("status") != "ok"
                or not seq
                or not (key := _observation_key(effects[0]))
            ):
                seen.clear()
                continue
            if key in seen:
                repeats.append({"kind": key[0], "previous_seq": seen[key], "seq": seq})
            seen[key] = seq
        elif kind == "workspace_probed":
            seen.clear()
        elif (
            kind == "control_decision"
            and payload.get("decision") == "reuse_verified_write"
        ):
            reused += 1
        elif kind == "step_started":
            steps += 1
        elif kind == "context_compacted":
            compactions += 1
            foldings += int(payload.get("count") or 0)
        elif kind == "user_input":
            steered += 1
        elif kind == "user_approval":
            approvals += 1
        elif kind == "binding_failed":
            replans += 1
        elif kind == "audit_reported":
            audit_rounds += 1
        elif kind == "debt_closed":
            debt_closed.append(str(payload.get("obligation_id") or ""))
        elif kind == "policy_decision":
            if str(payload.get("reason") or "").startswith("repeated identical"):
                repairs += 1
        elif index < run_start:
            # Counters above are historical. Never inherit a previous outcome.
            continue
        elif kind == "state_transition":
            phase = str(payload.get("to") or phase)
            reason = str(payload.get("reason") or reason)
        elif kind == "finalized":
            finalize_sha = str(payload.get("commit") or finalize_sha)
            evidence = str(payload.get("evidence_status") or evidence)
            accepted = True
        elif kind == "delivered":
            evidence = str(payload.get("evidence_status") or evidence)
            finalize = payload.get("finalize") or {}
            if isinstance(finalize, dict):
                finalize_sha = str(finalize.get("commit") or finalize_sha)

    return {
        "events": len(events),
        "model_calls": model_calls,
        "tokens": tokens,
        "estimated_calls": estimated_calls,
        "tool_calls": tool_calls,
        "repeat_observations": repeats,
        "reused_writes": reused,
        "steps": steps,
        "compactions": compactions,
        "folded_events": foldings,
        "steering_inputs": steered,
        "approvals": approvals,
        "replans": replans,
        "repair_vetoes": repairs,
        "audit_rounds": audit_rounds,
        "open_debt": [str(_payload(e).get("obligation_id") or "") for e in pending],
        "closed_debt": debt_closed,
        "final_phase": phase,
        "final_reason": reason,
        "finalize_sha": finalize_sha,
        "evidence_status": evidence,
        "accepted": accepted,
        "started_at": first_ts,
        "ended_at": last_ts,
    }


# Events that explain *why* a run stopped.
_BLOCKING_KINDS = (
    "policy_decision",
    "user_approval",
    "control_decision",
    "binding_failed",
    "user_question",
)


def blocking_reason(ledger_path: Any, *, task_id: str = "") -> str:
    """Last human-readable reason the run stopped, or an empty string.

    A blocked result carries only the phase, so without this a caller sees
    "blocked" and nothing else.  The ledger knows why; read it.
    """

    try:
        from xenon.ledger.store import Ledger

        events = Ledger(ledger_path, task_id or Path(str(ledger_path)).stem).read()
    except Exception:  # noqa: BLE001 — reporting must never fail the caller
        return ""
    return _last_blocking(latest_run_events(events))


def _answered_approvals(events: Sequence[Any]) -> set[int]:
    """The seqs of ``require_approval`` questions that were answered later.

    A question and its answer are one episode (#469 fixed the same shape for
    paid debts).  ``user_approval`` already decided nothing when it granted,
    but the *question* stayed in the list, so a run that asked for approval,
    got it and then delivered was explained by the question it had answered —
    ``xenon_blocking_reason`` answered a successful run with a mid-flight
    approval request and an empty ``next_step``.

    Matching is on the scope the policy asked for: an approval for a different
    scope does not close this question.
    """

    pending: dict[tuple[str, ...], list[int]] = {}
    answered: set[int] = set()
    for event in events:
        kind = getattr(getattr(event, "kind", None), "value", "")
        payload = _payload(event)
        if kind == "policy_decision":
            decision = str(
                getattr(payload.get("kind"), "value", payload.get("kind")) or ""
            )
            if decision != PolicyDecisionKind.REQUIRE_APPROVAL.value:
                continue
            scope = tuple(str(item) for item in (payload.get("scope") or ()))
            pending.setdefault(scope, []).append(int(getattr(event, "seq", 0) or 0))
        elif kind == "user_approval":
            scope = tuple(str(item) for item in (payload.get("scope") or ()))
            answered.update(pending.pop(scope, ()))
    return answered


def _last_blocking(events: Sequence[Any]) -> str:
    """Last human-readable reason the run stopped, or an empty string."""

    answered = _answered_approvals(events)
    for event in reversed(events):
        kind = getattr(getattr(event, "kind", None), "value", "")
        # An explicit Abort carries the final diagnosis. Earlier retry
        # advice can otherwise hide it in both the REPL and dashboard.
        if kind == "state_transition":
            transition = _payload(event)
            if transition.get("to") == "aborted" and transition.get("reason"):
                return str(transition["reason"])
        if kind not in _BLOCKING_KINDS:
            continue
        if int(getattr(event, "seq", 0) or 0) in answered:
            continue
        payload = _payload(event)
        reason = str(payload.get("reason") or "")
        if kind == "user_approval":
            if payload.get("approved") is False and reason:
                return f"审批未通过：{reason}"
            continue
        if kind == "user_question":
            # A blocked turn that asked the user something is not a failed
            # delivery: the run is *waiting*.  The payload carries `question`,
            # not `reason`, which is why this used to render as "未交付" with
            # no explanation at all (#402).
            question = str(payload.get("question") or "").strip()
            if question:
                return f"等待你的回答：{question}"
            continue
        if reason:
            scope = payload.get("scope") or ()
            if scope:
                return f"{reason}（范围：{', '.join(str(item) for item in scope)}）"
            return reason
    return ""


def render_timeline(rows: Sequence[dict[str, Any]]) -> str:
    return "\n".join(
        f"{row['seq']:>5}  {row['kind']:<20} {row['line']}" for row in rows
    )


def render_metrics(data: dict[str, Any]) -> str:
    lines = [
        f"events        {data['events']}",
        f"model calls   {data['model_calls']}  (estimated {data['estimated_calls']})",
        f"tokens        {data['tokens']}",
        f"tool calls    {data['tool_calls']}",
        f"reused writes {data.get('reused_writes', 0)}",
        f"possible repeats {len(data.get('repeat_observations', []))}",
        *(f"  {r['kind']}  #{r['previous_seq']} -> #{r['seq']}" for r in data.get("repeat_observations", [])),
        f"steps         {data['steps']}",
        f"compactions   {data['compactions']}  (folded {data['folded_events']} events)",
        f"steering      {data['steering_inputs']}  approvals {data['approvals']}",
        f"replans       {data['replans']}  repair vetoes {data['repair_vetoes']}",
        f"audit rounds  {data['audit_rounds']}",
        f"final phase   {data['final_phase']}  ({data['final_reason']})",
        f"accepted      {data['accepted']}  evidence {data['evidence_status'] or '-'}",
        f"finalize      {data['finalize_sha'] or '-'}",
        f"open debt     {', '.join(data['open_debt']) or '-'}",
    ]
    return "\n".join(lines)


#: How much each kind of event explains a non-delivery (#456).  Ordering is the
#: answer to "if I only read five lines, which five?" — a refused capability
#: beats a failed command, which beats a debt nobody paid.
_WHY_WEIGHT = {
    # A `require_approval` is a question (the answer arrives as `user_approval`,
    # and it outranks this); a `veto` is the decision that stopped the run, so
    # `_why_fact` splits them — see `_decision_weight`.
    "policy_decision": 2,
    "user_approval": 5,
    "state_transition": 5,
    "tool_interrupted": 4,
    "tool_receipt": 3,
    "step_verdict": 2,
    "debt_opened": 1,
    "binding_failed": 1,
}

_WHY_LIMIT = 5

#: Phases that end the run without a delivery and without a failed receipt.
_WHY_TERMINAL_FAILURES = frozenset({"failed", "aborted"})

_FAILED_STATUSES = frozenset({"failed", "denied", "timeout", "timed_out"})

#: A decisive fact has to fit on one line: a refused `shell` scope can carry an
#: entire script, and the point of `--why` is that five lines are readable.
_FACT_WIDTH = 160


def _short(text: str, width: int = _FACT_WIDTH) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= width else text[: width - 1] + "…"


def _why_fact(event: Any) -> dict[str, Any] | None:
    """One decisive line about this event, or ``None`` if it decides nothing."""

    kind = getattr(getattr(event, "kind", None), "value", "")
    payload = _payload(event)
    text = ""
    advice_input: dict[str, Any] = {}
    if kind == "tool_receipt":
        receipt = payload.get("receipt") or {}
        if not isinstance(receipt, dict):
            return None
        status = str(receipt.get("status") or "")
        if status not in _FAILED_STATUSES:
            return None
        error = str(receipt.get("error") or "").strip()
        text = f"{receipt.get('tool') or '?'} -> {status}" + (f": {error}" if error else "")
        # The raw error drives the advice; the rendered line is truncated for
        # display, so it must not be the advice's input.
        advice_input = {"status": status, "error": error}
    elif kind == "tool_interrupted":
        # An interrupted call has no receipt: saying "failed" would be a guess.
        text = (
            f"{payload.get('tool') or '?'} interrupted; "
            f"outcome={payload.get('outcome') or 'unknown'}"
        )
    elif kind == "step_verdict":
        status = str(payload.get("status") or "")
        if status in {"", "satisfied"}:
            return None
        detail = str(payload.get("reason") or payload.get("obligation_id") or "")
        text = f"步骤裁决 {status}" + (f": {detail}" if detail else "")
    elif kind == "policy_decision":
        weight = _decision_weight(payload.get("kind"))
        if weight == 0:
            return None  # `allow` decided nothing
        reason = str(payload.get("reason") or "")
        if not reason:
            return None
        scope = [str(item) for item in (payload.get("scope") or ())]
        shown = ", ".join(scope[:2])
        if len(scope) > 2:
            shown += ", …"
        where = f"（范围：{_short(shown, 80)}）" if shown else ""
        text = f"{payload.get('kind') or '?'}: {reason}{where}"
        return {
            "seq": int(getattr(event, "seq", 0) or 0),
            "kind": kind,
            "text": _short(text),
            "weight": weight,
            # A veto is a *run-level* refusal: the sentence a caller needs is
            # "raise the permission or do it yourself", not the loop's advice
            # to a model that no longer gets a turn.
            "advice_input": (
                {
                    "run_blocked": reason,
                    # Absent means "written before causes existed" — say unknown
                    # rather than deriving a code from the sentence.
                    "cause": str(payload.get("cause") or "unknown"),
                }
                if str(getattr(payload.get("kind"), "value", payload.get("kind")))
                == PolicyDecisionKind.VETO.value
                else {}
            ),
        }
    elif kind == "state_transition":
        # A run that crashes has no failed receipt and no denied policy: the
        # only witness is the transition itself.  Leaving it out made
        # `blocking_reason` print the right `reason` next to
        # "决定性事实 无", which reads as "nothing decided this".
        target = str(payload.get("to") or "")
        if target not in _WHY_TERMINAL_FAILURES:
            return None
        reason = str(payload.get("reason") or "").strip()
        if not reason:
            return None
        failure = payload.get("failure")
        text = ("运行失败：" if target == "failed" else "运行中止：") + reason
        inputs: dict[str, Any] = {}
        if isinstance(failure, dict) and failure:
            inputs["run_failure"] = dict(failure)
        if payload.get("cause"):
            inputs["cause"] = str(payload["cause"])
        return {
            "seq": int(getattr(event, "seq", 0) or 0),
            "kind": kind,
            "text": _short(text),
            "weight": _WHY_WEIGHT["state_transition"],
            "advice_input": inputs,
        }
    elif kind == "user_approval":
        reason = str(payload.get("reason") or "")
        if not reason:
            return None
        if payload.get("approved") is not False:
            return None
        text = f"审批未通过：{reason}"
    elif kind == "debt_opened":
        text = f"{payload.get('obligation_id') or '?'}: {payload.get('reason') or ''}"
    elif kind == "binding_failed":
        text = str(payload.get("reason") or payload.get("text") or "binding failed")
    if not text:
        return None
    return {
        "seq": int(getattr(event, "seq", 0) or 0),
        "kind": kind,
        "text": _short(text),
        "weight": _WHY_WEIGHT.get(kind, 0),
        "advice_input": advice_input,
    }


def _decision_weight(kind: Any) -> int:
    """A veto stops the run; a pending approval is only a question."""

    value = str(getattr(kind, "value", kind) or "")
    if value == PolicyDecisionKind.VETO.value:
        return 5
    if value == PolicyDecisionKind.REQUIRE_APPROVAL.value:
        return 2
    return 0


def _obligation_row(item: Any) -> dict[str, Any]:
    """One coverage entry, only the fields a reader can act on."""

    if not isinstance(item, dict):
        return {}
    return {
        "id": str(item.get("obligation_id") or ""),
        "kind": str(item.get("kind") or ""),
        "target": str(item.get("target") or ""),
        "status": str(item.get("status") or ""),
        "fact_ids": [str(fact) for fact in (item.get("fact_ids") or ())],
    }


def _block_code(facts: Sequence[dict[str, Any]], *, delivered: bool) -> str:
    """Why the run stopped, as a token — projected, never inferred from prose.

    The kernel writes the code where it knows the cause (a policy veto, the
    budget, a missing approver).  This reads the first one that appears and
    otherwise says `unknown`: guessing from the sentence would make the code
    change meaning the day someone rewords a reason.
    """

    if delivered:
        return ""
    # Last, not first: a run can be refused several times before the one that
    # ends it (read-only, then a missing approver).  The cause a caller needs to
    # act on is the one that actually stopped the run.
    for fact in reversed(list(facts)):
        inputs = fact.get("advice_input") or {}
        code = str(inputs.get("cause") or "").strip()
        if code:
            return code
        failure = inputs.get("run_failure")
        if isinstance(failure, dict):
            kind = str(failure.get("kind") or "").strip()
            if kind:
                return kind
    return "unknown"


def _next_step(facts: Sequence[dict[str, Any]], debt: Sequence[str]) -> str:
    """The one sentence a reader can act on.  Advice is reused, never rewritten."""

    for fact in facts:
        inputs = fact.get("advice_input") or {}
        if "run_failure" in inputs:
            advice = advice_for_run_failure(inputs["run_failure"])
            if advice:
                return advice
        elif "run_blocked" in inputs:
            advice = advice_for_blocked_run(str(inputs["run_blocked"]))
            if advice:
                return advice
        elif inputs:
            advice = advice_for_failure(inputs)
            if advice:
                return advice
    if debt:
        return f"补上能兑现「{'、'.join(debt[:2])}」的回执，再重新交付。"
    return ""


#: Kinds that can decide one call without producing a receipt.
_DECIDING_KINDS = frozenset(
    {"policy_decision", "user_approval", "debt_opened", "debt_closed", "debt_accepted"}
)


def tool_chain(
    events: Sequence[Any],
    *,
    tool: str = "",
    call_id: str = "",
    seq: int | None = None,
    limit: int = 10,
) -> dict[str, Any]:
    """One tool call's causal line: who asked, what happened, who reused it (#447).

    A ledger records receipts, but the question people actually ask is
    "why was *this* call vetoed / what did it prove / did anything rely on it?".
    Answering that means walking five kinds of event at once: the step that
    proposed the call, the call's own start and receipt, the decision that
    stopped it (if any), the verdict it produced, and later claims that cite its
    facts.

    Selection: ``call_id`` picks one call; ``seq`` picks the call nearest that
    event; ``tool`` returns every call of that tool in order; nothing returns the
    most recent call.  A call with no receipt is reported as ``unknown`` — never
    as a success, because an interrupted call may or may not have run.
    """

    events = list(events)
    calls = _tool_calls(events)
    attempts = _vetoed_attempts(events, calls)
    entries = [
        {"seq": int(row["start_seq"]), "tool": row["tool"], "call_id": row["call_id"], "row": row}
        for row in calls
    ] + [
        {
            "seq": int(row["call"]["seq"]),
            "tool": row["call"]["tool"],
            "call_id": "",
            "chain": row,
        }
        for row in attempts
    ]
    entries.sort(key=lambda item: item["seq"])
    if not entries:
        return {"calls": [], "selected": None, "note": "账本里没有工具调用"}

    wanted = (call_id or "").strip()
    name = (tool or "").strip().lower()
    if wanted:
        chosen = [item for item in entries if item["call_id"] == wanted]
    elif seq is not None:
        chosen = [item for item in entries if item["seq"] <= seq][-1:]
    elif name:
        chosen = [item for item in entries if item["tool"].lower() == name]
    else:
        chosen = entries[-1:]

    if not chosen:
        return {
            "calls": [item["call_id"] for item in entries if item["call_id"]][-limit:],
            "selected": None,
            # Same keys as a hit: a caller should not need two shapes.
            "rows": [],
            "note": "没有匹配的调用；calls 列出账本里的 call_id",
        }

    rows = [
        item["chain"] if "chain" in item else _chain_for(item["row"], events)
        for item in chosen[-limit:]
    ]
    selected = rows[0] if len(rows) == 1 else None
    return {
        "calls": [item["call_id"] for item in entries if item["call_id"]],
        "selected": selected,
        "rows": [] if selected is not None else rows,
    }


def _kind_of(event: Any) -> str:
    return str(
        getattr(getattr(event, "kind", None), "value", getattr(event, "kind", ""))
    )


def _tool_calls(events: Sequence[Any]) -> list[dict[str, Any]]:
    """Every dispatched call, paired with its receipt or marked unknown."""

    started: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for event in events:
        kind = _kind_of(event)
        payload = _payload(event)
        if kind == "tool_started":
            call = str(payload.get("call_id") or "")
            if not call:
                continue
            started[call] = {
                "call_id": call,
                "tool": str(payload.get("tool") or ""),
                "params": payload.get("params") or {},
                "start_seq": int(getattr(event, "seq", 0) or 0),
                "step_id": getattr(event, "step_id", None) or "",
                "receipt": None,
                "interrupted": None,
            }
            order.append(call)
        else:
            # A receipt nests its identity: {"receipt": {...}, "fact_ids": [...]}.
            receipt_body = payload.get("receipt") if kind == "tool_receipt" else None
            raw_call = (
                (receipt_body or {}).get("call_id")
                if kind == "tool_receipt"
                else payload.get("call_id")
            )
            if kind not in {"tool_receipt", "tool_interrupted"} or not raw_call:
                continue
            call = str(raw_call)
            row = started.get(call)
            if row is None:  # a receipt whose start was compacted away
                row = {
                    "call_id": call,
                    "tool": str(payload.get("tool") or ""),
                    "params": {},
                    "start_seq": int(getattr(event, "seq", 0) or 0),
                    "step_id": getattr(event, "step_id", None) or "",
                    "receipt": None,
                    "interrupted": None,
                }
                started[call] = row
                order.append(call)
            slot = int(getattr(event, "seq", 0) or 0), payload
            if kind == "tool_receipt":
                row["receipt"] = slot
            else:
                row["interrupted"] = slot
    return [started[call] for call in order]


def _vetoed_attempts(
    events: Sequence[Any], calls: Sequence[dict[str, Any]]
) -> list[dict[str, Any]]:
    """A veto stops a call *before* `tool_started`, so it leaves only a decision.

    Reporting only calls that started would answer "why was this vetoed?" with
    silence — the veto is the whole event. These rows are marked as attempts:
    there is no call_id and no receipt, because nothing ran.
    """

    # A veto belongs to a started call only when it names that call's tool: the
    # gate refuses *the action*, and an action that started is still running.
    open_tools = {
        row["tool"].lower()
        for row in calls
        if row["receipt"] is None and row["interrupted"] is None
    }
    attempts: list[dict[str, Any]] = []
    for event in events:
        if _kind_of(event) != "policy_decision":
            continue
        payload = _payload(event)
        if str(payload.get("kind") or "") != PolicyDecisionKind.VETO.value:
            continue
        scope = [str(item) for item in (payload.get("scope") or ())]
        if not scope:
            continue
        at = int(getattr(event, "seq", 0) or 0)
        if scope[0].lower() in open_tools:
            continue  # the decision belongs to a call that did start
        attempts.append(
            {
                "call": {
                    "call_id": "",
                    "tool": scope[0],
                    "seq": at,
                    "status": "vetoed",
                    "exit_code": None,
                    "error": "",
                    "outcome_unknown": False,
                    "declared_effects": [],
                    "observed_effects": [],
                },
                "trigger": {"step_id": getattr(event, "step_id", None) or "", "params": {}},
                "decisions": [
                    {
                        "seq": at,
                        "kind": "policy_decision",
                        "decision": "veto",
                        "reason": str(payload.get("reason") or ""),
                        "approved": None,
                    }
                ],
                "verdict": None,
                "reused_by": [],
            }
        )
    return attempts


def _chain_for(row: dict[str, Any], events: Sequence[Any]) -> dict[str, Any]:
    """The five parts, for one call.  Missing parts are empty, not invented."""

    call_seq = int(row["start_seq"])
    receipt_seq, receipt = row["receipt"] or (0, {})
    interrupted_seq, interrupted = row["interrupted"] or (0, {})
    end_seq = receipt_seq or interrupted_seq or call_seq
    observed = (receipt.get("receipt") or {}) if receipt else {}

    trigger: dict[str, Any] = {"step_id": row["step_id"], "params": row["params"]}
    for event in events:
        if int(getattr(event, "seq", 0) or 0) > call_seq:
            break
        kind = _kind_of(event)
        if kind == "step_started" and getattr(event, "step_id", None) == row["step_id"]:
            payload = _payload(event)
            trigger["intent"] = payload.get("intent") or payload.get("action")
            trigger["step_kind"] = payload.get("kind") or ""
        elif kind == "plan_accepted":
            for step in _payload(event).get("steps") or ():
                if isinstance(step, dict) and step.get("id") == row["step_id"]:
                    trigger["plan_step"] = {
                        "kind": step.get("kind") or "",
                        "intent": step.get("intent") or "",
                    }

    decisions = []
    for event in events:
        at = int(getattr(event, "seq", 0) or 0)
        if at > end_seq and not interrupted_seq:
            continue
        if _kind_of(event) not in _DECIDING_KINDS:
            continue
        payload = _payload(event)
        scope = [str(item) for item in (payload.get("scope") or ())]
        names = {item.lower() for item in scope}
        if row["tool"].lower() in names or (payload.get("call_id") or "") == row["call_id"]:
            decisions.append(
                {
                    "seq": at,
                    "kind": _kind_of(event),
                    "decision": str(
                        payload.get("decision") or payload.get("kind") or ""
                    ),
                    "reason": str(payload.get("reason") or ""),
                    "approved": payload.get("approved"),
                }
            )

    verdict = None
    for event in events:
        at = int(getattr(event, "seq", 0) or 0)
        if at < end_seq or _kind_of(event) != "step_verdict":
            continue
        if (getattr(event, "step_id", None) or "") != row["step_id"]:
            continue
        payload = _payload(event)
        verdict = {
            "seq": at,
            "stage": str(payload.get("stage") or ""),
            "status": str(payload.get("status") or ""),
            "reason": str(payload.get("reason") or ""),
            "fact_ids": [str(item) for item in (payload.get("fact_ids") or ())],
        }
        break

    fact_ids = {str(item) for item in (receipt.get("fact_ids") or ())} if receipt else set()
    if verdict:
        fact_ids.update(verdict["fact_ids"])
    reused_by = []
    if fact_ids:
        for event in events:
            at = int(getattr(event, "seq", 0) or 0)
            if at <= end_seq:
                continue
            payload = _payload(event)
            cited = {str(item) for item in (payload.get("fact_ids") or ())}
            if not cited & fact_ids:
                continue
            reused_by.append(
                {
                    "seq": at,
                    "kind": _kind_of(event),
                    "detail": _reuse_detail(event, payload),
                }
            )

    status = "unknown"
    exit_code = None
    error = ""
    if receipt:
        status = str(observed.get("status") or "unknown")
        exit_code = observed.get("exit_code")
        error = str(observed.get("error") or "")
    elif interrupted:
        error = str(interrupted.get("reason") or "")

    return {
        "call": {
            "call_id": row["call_id"],
            "tool": row["tool"],
            "seq": call_seq,
            "status": status,
            "exit_code": exit_code,
            "error": error,
            # An interrupted call may or may not have run; saying so is the
            # whole point of recording TOOL_INTERRUPTED separately.
            "outcome_unknown": bool(interrupted) or not receipt,
            "declared_effects": list(observed.get("declared_effects") or ()),
            "observed_effects": list(observed.get("observed_effects") or ()),
        },
        "trigger": trigger,
        "decisions": decisions,
        "verdict": verdict,
        "reused_by": reused_by,
    }


def _reuse_detail(event: Any, payload: dict[str, Any]) -> str:
    kind = _kind_of(event)
    if kind == "claim_resolved":
        return f"{payload.get('claim_id') or '?'} → {payload.get('status') or '?'}"
    if kind == "debt_opened":
        return f"debt {payload.get('obligation_id') or '?'}: {payload.get('reason') or ''}"
    return str(payload.get("reason") or payload.get("status") or "")


def render_chain(data: dict[str, Any]) -> str:
    """Six to ten lines per call: a card, not a JSON dump."""

    selected = data.get("selected")
    if not selected:
        rows = data.get("rows") or []
        if not rows:
            return data.get("note") or "没有匹配的调用"
        return "\n\n".join(render_chain({"selected": row}) for row in rows)

    call = selected["call"]
    trigger = selected["trigger"]
    plan_step = trigger.get("plan_step") if isinstance(trigger.get("plan_step"), dict) else {}
    attempt = not call["call_id"]
    lines = [
        (
            f"尝试    {call['tool'] or '?'} · 未执行 · seq {call['seq']}"
            if attempt
            else f"调用    {call['tool'] or '?'} · {call['call_id']} · seq {call['seq']}"
        ),
        "触发    "
        + (trigger.get("step_id") or "?")
        + (f" · {plan_step.get('kind')}" if plan_step.get("kind") else ""),
        "结果    "
        + (
            "被拒，未执行"
            if call["status"] == "vetoed"
            else (
                "unknown（没有回执：可能跑过，也可能没跑）"
                if call["outcome_unknown"]
                else call["status"]
            )
        ),
    ]
    if call["exit_code"] is not None:
        lines.append(f"退出码  {call['exit_code']}")
    if call["observed_effects"] or call["declared_effects"]:
        lines.append(
            "效应    观测 "
            + (", ".join(call["observed_effects"]) or "-")
            + " / 声明 "
            + (", ".join(call["declared_effects"]) or "-")
        )
    for decision in selected["decisions"][:2]:
        lines.append(
            f"决定    {decision['decision'] or decision['kind']}: "
            f"{_short(decision['reason'], 80)}"
        )
    verdict = selected["verdict"]
    if verdict:
        lines.append(
            f"裁决    {verdict['stage']} {verdict['status']}: "
            f"{_short(verdict['reason'], 80)}"
        )
    if selected["reused_by"]:
        cited = "；".join(
            f"{item['kind']} {item['detail']}" for item in selected["reused_by"][:3]
        )
        lines.append(f"被引用  {cited}")
    if call["error"]:
        lines.append(f"错误    {_short(call['error'], 100)}")
    return "\n".join(lines)


def why(events: Iterable[Any]) -> dict[str, Any]:
    """Conclusion first, then at most five decisive facts (#456).

    Same contract as ``timeline``/``metrics``: a pure fold over an append-only
    ledger, no model, no workspace, no clock.  The point is that "why did this
    not deliver?" is answerable after the worktree is gone.
    """

    history = tuple(events)
    events = latest_run_events(history)
    pending = open_debt_events(events)
    totals = _metrics(events, pending)
    blocking = _last_blocking(events)
    delivery = delivery_record(events)
    delivered = bool(delivery)
    # The gate's own words first: a state transition's reason can be a bare
    # token ("test"), which is useless as an answer to "why not delivered?".
    # A delivered run did not stop for a reason, so printing one — the approval
    # it asked for and got — reads as a failure that never happened.
    reason = "" if delivered else (blocking or str(totals["final_reason"] or ""))
    if not delivered and totals["accepted"] and not reason:
        reason = "已收尾，但账本里没有 delivered 事件或交付记录无效"
    open_debt = [
        str(item.get("reason") or item.get("obligation_id") or "") for item in map(_payload, pending)
    ]
    proof: dict[str, Any] = {}
    obligations: list[dict[str, Any]] = []
    for event in events:
        kind = getattr(getattr(event, "kind", None), "value", "")
        if kind == "audit_reported":
            # The *coverage* is what the audit bound each declared obligation to.
            # Without it, `evidence: verified` is a word with no denominator: a
            # run whose only obligation was `no_stray_changes` (satisfied by a
            # workspace probe) reads exactly like one whose edits were bound to
            # file facts.  Last observation wins: that is the audit the delivery
            # decision used.
            items = _payload(event).get("coverage") or ()
            if items:
                obligations = [_obligation_row(item) for item in items]
    if delivered:
        finalize = delivery.get("finalize") or {}
        verdicts = delivery.get("verdicts") or ()
        proof = {
            "claims": len(delivery.get("claims") or ()),
            "satisfied": sum(
                1
                for verdict in verdicts
                if isinstance(verdict, dict) and verdict.get("status") == "satisfied"
            ),
            "verified_paths": list(
                finalize.get("verified_paths") or ()
            )
            if isinstance(finalize, dict)
            else [],
        }
        proof["obligations"] = obligations
    open_sequences = {event.seq for event in pending}
    answered = _answered_approvals(events)
    candidates: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for fact in map(_why_fact, events):
        if not fact:
            continue
        # A fact "decided" the run only if it was still true at the end.  A debt
        # that was paid, or a step whose verdict was repaired, explains a hiccup
        # — and a run that delivered proves it was resolved.  Listing them under
        # "决定性事实" made delivered runs look like they had gone wrong.
        if fact["kind"] == "debt_opened" and fact["seq"] not in open_sequences:
            continue
        if fact["kind"] == "step_verdict" and delivered:
            continue
        if fact["kind"] == "policy_decision" and fact["seq"] in answered:
            continue
        # A stalled loop repeats the same veto every round; five slots should
        # not all say the same thing (same lesson as the dashboard fold).
        signature = (fact["kind"], fact["text"])
        if signature in seen:
            continue
        seen.add(signature)
        candidates.append(fact)
    candidates.sort(key=lambda fact: (-fact["weight"], -fact["seq"]))
    facts = sorted(candidates[:_WHY_LIMIT], key=lambda fact: fact["seq"])
    return {
        "events": len(history),
        "delivered": delivered,
        "status": "delivered" if delivered else "not delivered",
        "evidence_status": totals["evidence_status"],
        "final_phase": totals["final_phase"],
        "reason": reason,
        "open_debt": open_debt,
        "facts": facts,
        "proof": proof,
        "code": _block_code(facts, delivered=delivered),
        "next_step": _next_step(facts, open_debt),
        "hidden_facts": max(0, len(candidates) - len(facts)),
    }


def render_why(data: dict[str, Any]) -> str:
    head = "已交付" if data["delivered"] else "未交付"
    evidence = data["evidence_status"] or "-"
    lines = [f"结论      {head} · evidence={evidence} · phase={data['final_phase'] or '-'}"]
    if not data["delivered"]:
        # A delivered run does not need "why it stopped" — it needs the proof
        # line below.  Asking for a reason there just prints the phase name.
        lines.append(f"原因      {data['reason'] or '（账本里没有给出原因）'}")
    if data["facts"]:
        lines.append(f"决定性事实 {len(data['facts'])} 条" + (
            f"（另有 {data['hidden_facts']} 条已省略，见 --timeline）"
            if data["hidden_facts"]
            else ""
        ))
        for fact in data["facts"]:
            lines.append(f"  {fact['seq']:>5}  {fact['kind']:<16} {fact['text']}")
    else:
        lines.append("决定性事实 无（没有失败回执、被拒策略或未兑现的债）")
    if data["delivered"]:
        proof = data.get("proof") or {}
        if not proof:
            lines.append(
                f"依据      evidence={evidence}"
                "（账本里没有 delivered 事件，只能引用 finalizer 的自述）"
            )
        else:
            paths = proof.get("verified_paths") or []
            listed = f"（{', '.join(paths[:3])}{'…' if len(paths) > 3 else ''}）" if paths else ""
            lines.append(
                f"依据      {proof.get('satisfied', 0)}/{proof.get('claims', 0)} 条声明"
                f"有回执 · {len(paths)} 个文件被核实{listed}"
            )
    if data["open_debt"]:
        lines.append(f"未兑现   {', '.join(data['open_debt'])}")
    if data["next_step"]:
        lines.append(f"下一步   {data['next_step']}")
    return "\n".join(lines)
