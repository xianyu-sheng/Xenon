#!/usr/bin/env python
"""Delivery report: the artifact a reviewer reads.

The report is the artifact a reviewer reads: what the agent claimed, what the
receipts actually prove, and where those two disagree.  It is deliberately
read-only and offline — the ledger supplies the facts. An optional result snapshot can
flag a discrepancy but cannot supply proof.

Callable from the CLI (``xenon report``) and from ``scripts/delivery_report.py``.
"""

from __future__ import annotations

import argparse
import json
import re
from collections import deque
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from xenon.kernel.claim_recovery import recovered_tests
from xenon.kernel.contracts import (
    DELIVERY_ROLLBACK_OBLIGATION,
    Claim,
    PropositionKind,
    ResolutionStatus,
)
from xenon.kernel.controller import ClaimResolver, facts_from_events
from xenon.kernel.lookup import answer_fact
from xenon.kernel.paths import path_key
from xenon.kernel.view_consistency import check as check_view
from xenon.ledger.projections import (
    delivery_record,
    latest_run_events,
    open_debt_events,
    tool_call_rows,
)
from xenon.ledger.store import Ledger
from xenon.replay import resolve_ledger
from xenon.utils.redact import redact_text

SCHEMA = "xenon.delivery_report/v1"
#: The schema version as a number, so a CI gate can refuse a report it does
#: not understand instead of silently reading fields that moved.
SCHEMA_VERSION = 1


def _payload(event: Any) -> Mapping[str, Any]:
    value = getattr(event, "payload", {})
    return value if isinstance(value, Mapping) else {}


def _kind(event: Any) -> str:
    kind = getattr(event, "kind", "")
    return getattr(kind, "value", str(kind))


def redact(value: Any, *, home: Path | None = None) -> Any:
    """Remove the local home path and obvious credentials from report text."""

    if isinstance(value, Mapping):
        return {str(k): redact(v, home=home) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(item, home=home) for item in value]
    if not isinstance(value, str):
        return value
    text = value
    home = home or Path.home()
    try:
        text = text.replace(str(home), "~")
        text = text.replace(str(home).replace("\\", "/"), "~")
    except (OSError, ValueError):
        pass
    return redact_text(text)


def _first(events: Sequence[Any], kind: str) -> Mapping[str, Any]:
    for event in events:
        if _kind(event) == kind:
            return _payload(event)
    return {}


def _last(events: Sequence[Any], kind: str) -> Mapping[str, Any]:
    for event in reversed(events):
        if _kind(event) == kind:
            return _payload(event)
    return {}


def _all(events: Sequence[Any], kind: str) -> list[Mapping[str, Any]]:
    return [_payload(event) for event in events if _kind(event) == kind]


def _model_from(constraints: Iterable[Any]) -> str:
    for item in constraints:
        text = str(item)
        if text.startswith("model:"):
            return text.partition(":")[2]
    return ""


def _phase(events: Sequence[Any]) -> str:
    for event in reversed(events):
        if _kind(event) != "state_transition":
            continue
        target = _payload(event).get("to")
        if target:
            return str(target)
    return ""


def recorded_result(
    events: Sequence[Any], task_id: str, snapshot: Path | None
) -> dict[str, Any]:
    """Project delivery facts only from the chain, checking the optional cache."""
    delivered = delivery_record(events)
    final = _last(events, "finalized")
    result = {
        "task_id": _first(events, "task_started").get("task_id") or task_id,
        "phase": _phase(events) or ("finalized" if final else ""),
        "accepted": bool(delivered),
        "evidence_status": str(final.get("evidence_status") or "unverified"),
        "finalize_sha": final.get("commit") or None,
        "answer": str(delivered.get("answer") or ""),
    }
    if snapshot is None:
        return {**result, "snapshot": {"status": "unchecked"}}
    try:
        cached = json.loads(snapshot.read_text(encoding="utf-8"))
        if not isinstance(cached, dict):
            raise ValueError("expected a result object")
    except FileNotFoundError:
        return {**result, "snapshot": {"status": "absent"}}
    except (OSError, ValueError, RecursionError):
        return {**result, "snapshot": {"status": "invalid"}}

    # Plan text can exist without a delivery. Never use it as an answer.
    if not delivered:
        cached.pop("answer", None)
    if cached.get("finalize_sha") == "":
        cached["finalize_sha"] = None
    conflicts = [
        key for key, value in result.items()
        if key in cached and (
            cached[key] != value or type(cached[key]) is not type(value)
        )
    ]
    return {
        **result,
        "snapshot": {
            "status": "conflict" if conflicts else "consistent",
            "conflicts": conflicts,
        },
    }


def snapshot_problem(snapshot: Mapping[str, Any]) -> str:
    if snapshot.get("status") == "invalid":
        return "invalid result snapshot"
    if snapshot.get("status") == "conflict":
        return "result snapshot conflict: " + ", ".join(snapshot["conflicts"])
    return ""


def gate_verdict(
    *,
    evidence_status: str,
    answer_verified: bool,
    contradictions: Sequence[Mapping[str, Any]],
    gaps: Sequence[Mapping[str, Any]],
    integrity_valid: bool,
    delivered: bool,
    snapshot_error: str = "",
) -> dict[str, Any]:
    """Whether a CI gate may pass this run — and why, in one word.

    ``evidence_status`` alone is the wrong input for a merge gate.  It answers
    "do the receipts back the claims", not "is this fit to land".  A run can be
    ``verified`` while proving nothing anyone asked for, and a run can be
    ``partial`` while every claim it made is true.  Both have happened.

    So the gate is its own decision, with its own vocabulary:

    * ``pass``    — claims bound, no contradictions, no open gaps;
    * ``warn``    — nothing dishonest, but work is demonstrably unfinished;
    * ``block``   — a contradiction, broken chain, snapshot problem or
      unresolved delivery rollback.

    This is deliberately conservative: ``warn`` never passes silently.  A team
    gate that cannot tell "done" from "not done" is worse than no gate.
    """

    reasons: list[str] = []

    if not integrity_valid:
        # Everything downstream reads this ledger.  If the chain does not
        # verify, no conclusion drawn from it is safe to act on.
        return {
            "decision": "block",
            "reasons": ["ledger integrity check failed"],
            "summary": "the ledger itself does not verify",
        }

    # A commit may remain in the workspace. A missing or raising rollback
    # hook opens this debt without emitting a rollback_failed attempt.
    rollback_error = ""
    if any(gap.get("id") == DELIVERY_ROLLBACK_OBLIGATION for gap in gaps):
        rollback_error = "delivery rollback unresolved. The commit may still be present"
        reasons.append(rollback_error)
    if snapshot_error:
        reasons.append(snapshot_error)
    if contradictions:
        reasons.append(
            f"{len(contradictions)} claim(s) the receipts do not support"
        )
    if gaps:
        reasons.append(f"{len(gaps)} obligation(s) left unmet")
    if not delivered:
        reasons.append("the run delivered no answer")

    if rollback_error or contradictions or snapshot_error:
        decision = "block"
    elif gaps or not delivered:
        decision = "warn"
    else:
        decision = "pass"

    if decision == "pass":
        summary = (
            "every claim is bound to a receipt and every obligation is met"
            if answer_verified
            else "no unmet obligation; the answer is not verified"
        )
    elif decision == "warn":
        summary = "nothing contradicted, but the work is not finished"
    elif rollback_error or snapshot_error:
        summary = rollback_error or snapshot_error
    else:
        summary = "a claim is refused by the facts, or the ledger is unsound"

    return {"decision": decision, "reasons": reasons, "summary": summary}


def _receipt_effects(
    receipts: Sequence[Mapping[str, Any]],
    workspace: str,
) -> tuple[list[dict[str, Any]], list[str], list[dict[str, Any]]]:
    """Keep historical effects separate from the finalizer's verified paths."""
    runs: list[dict[str, Any]] = []
    # Use the recorded workspace, never the machine replaying this ledger.
    paths: dict[str, str] = {}
    pending: dict[str, dict[str, Any]] = {}
    failed: list[dict[str, Any]] = []
    for item in receipts:
        receipt = item.get("receipt") or {}
        status = receipt.get("status")
        new_failures: dict[str, dict[str, Any]] = {}
        for effect in receipt.get("effects") or []:
            if not isinstance(effect, Mapping):
                continue
            kind = effect.get("type")
            if kind == "test_run":
                runs.append(
                    {
                        "command": str(effect.get("command") or ""),
                        "target": str(effect.get("target") or ""),
                        "passed": int(effect.get("passed") or 0),
                        "failed": int(effect.get("failed") or 0),
                        "errors": int(effect.get("errors") or 0),
                        "skipped": int(effect.get("skipped") or 0),
                        "exit_code": effect.get("exit_code"),
                    }
                )
                continue
            if kind not in ("fs_write", "fs_delete"):
                continue
            targets = effect.get("paths") or [effect.get("path")]
            if not isinstance(targets, (list, tuple)):
                continue
            hashes = effect.get("hashes") or {}
            for path in targets:
                if not isinstance(path, str) or not path:
                    continue
                key = path_key(path, workspace)
                paths.setdefault(key, path)
                changed = effect.get("changed")
                failure = status in ("failed", "timeout") and changed is True
                prior = pending.get(key)
                if not failure and not (
                    prior and status == "ok" and (changed is True or kind == "fs_write")
                ):
                    continue
                digest = hashes.get(path) if isinstance(hashes, Mapping) else None
                record = {
                    "call_id": receipt.get("call_id"),
                    "receipt_id": receipt.get("receipt_id"),
                    "status": status,
                    "type": kind,
                    "path": path,
                    "sha256": digest,
                }
                if prior:
                    relation = _file_relation(prior, kind, digest)
                    prior.setdefault("followups", []).append(
                        {**record, "changed": changed, "relation": relation}
                    )
                if failure:
                    failed.append(record)
                    new_failures[key] = record
        pending.update(new_failures)
    return runs, sorted(paths.values()), failed


def _file_relation(prior: Mapping[str, Any], kind: str, digest: Any) -> str:
    """Compare to the failed effect, without inferring intent or recovery."""
    if kind == "fs_delete":
        return "deleted"
    if prior["type"] == "fs_delete":
        return (
            "present"
            if isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest)
            else "unknown"
        )
    original = prior["sha256"]
    if not all(
        isinstance(h, str) and re.fullmatch(r"[0-9a-f]{64}", h)
        for h in (original, digest)
    ):
        return "unknown"
    return "same_content" if original == digest else "different_content"


def _failure_history(delivery: Mapping[str, Any]) -> Iterable[str]:
    for entry in delivery.get("failed_file_effects", ()):
        yield f"- Change reported at failed call time: `{entry['path']}` (`{entry['call_id']}`)"
        for later in entry.get("followups", ()):
            yield f"  - `{later['call_id']}` ({later['status']}) compared with failed call: {later['relation']}"


def _failed_paths(delivery: Mapping[str, Any]) -> list[str]:
    return sorted({item["path"] for item in delivery.get("failed_file_effects", ())})


def _check_bindings(
    events: Sequence[Any],
) -> list[tuple[Mapping[str, Any], Mapping[str, Any] | None]]:
    """Pair each proposal with its own resolution, then replay that binding.

    The runtime records a batch of proposals first and then one resolution per
    proposal, in the same order.  A claim id may repeat within a run, so
    resolutions are matched by occurrence (the oldest unpaired proposal with
    that id), never by id alone: an id-keyed map let the last row win for every
    claim sharing the id.  Each bound row is re-derived against its own
    proposal's target, so a fact can only ever back the claim it matches.

    A resolution left over after every proposal with its id has been paired is
    a conflict: the id is held as unresolved, in either order, rather than
    letting the extra record quietly pass or fail a claim.

    Returns ``(proposal, resolution)`` in proposal order; ``resolution`` is
    ``None`` when nothing was recorded for that proposal.
    """
    proposals: list[Mapping[str, Any]] = []
    outcomes: list[Mapping[str, Any] | None] = []
    keys: list[str] = []
    waiting: dict[str, deque[int]] = {}
    conflicted: set[str] = set()
    facts = None
    for event in events:
        kind = _kind(event)
        if kind not in {"claim_proposed", "claim_resolved"}:
            continue
        row = _payload(event)
        key = str(row.get("claim_id") or row.get("id") or "")
        if kind == "claim_proposed":
            waiting.setdefault(key, deque()).append(len(proposals))
            proposals.append(row)
            outcomes.append(None)
            keys.append(key)
            continue
        if key not in waiting:
            continue  # a resolution with no proposal at all backs no claim
        if not waiting[key]:
            # More resolutions than proposals for this id.  The extra one cannot
            # be assigned to a proposal, so it must not be dropped: every claim
            # sharing the id is held as unresolved below.
            conflicted.add(key)
            continue
        index = waiting[key].popleft()
        if row.get("status") != "bound":
            outcomes[index] = row
            continue
        proposal = proposals[index]
        try:
            if facts is None:
                facts = facts_from_events(events)
            claim = Claim(
                id=key, kind=PropositionKind(proposal.get("kind")),
                target=str(proposal.get("target") or ""),
                expect=dict(proposal.get("expect") or {}),
                since_seq=int(proposal.get("since_seq") or 0),
            )
            binding = ClaimResolver().resolve_facts(
                claim, tuple(f for f in facts if f.seq < event.seq)
            )
            valid = (
                bool(key) and binding.status is ResolutionStatus.BOUND
                and bool(binding.fact_ids)
                and tuple(row.get("fact_ids") or ()) == binding.fact_ids
            )
        except (KeyError, TypeError, ValueError, AttributeError):
            valid = False
        outcomes[index] = row if valid else {
            "status": "unresolved",
            "reason": "recorded binding is not supported by this run's facts",
        }
    for index, key in enumerate(keys):
        if key in conflicted:
            outcomes[index] = {
                "status": "unresolved",
                "reason": "conflicting resolutions are recorded for this claim id",
            }
    return list(zip(proposals, outcomes, strict=True))


def build_report(
    ledger_path: Path, *, result_path: Path | None = None
) -> dict[str, Any]:
    ledger = Ledger.open(ledger_path)
    history = ledger.read()
    integrity = ledger.verify()
    events = latest_run_events(history)

    started = _first(events, "task_started")
    intake = _first(events, "intake_recorded")
    finalize_started = _last(events, "finalize_started")

    result = recorded_result(
        events, ledger.task_id, result_path or ledger_path.with_suffix(".result.json")
    )
    problem = snapshot_problem(result["snapshot"])

    receipts = _all(events, "tool_receipt")
    runs, receipt_paths, failed_effects = _receipt_effects(
        receipts, str(started.get("workspace") or "")
    )
    # A start without a receipt is the one thing the record says about a crash:
    # some call may have run and nobody knows.  Surface it; never infer success.
    unknown_calls: list[dict[str, Any]] = []
    for row in tool_call_rows(events):
        if not row["started"] or row["receipt"] is not None:
            continue
        note = row["interrupted"][1] if row["interrupted"] else {}
        unknown_calls.append(
            {
                "call_id": row["call_id"],
                "tool": row["tool"],
                "outcome": str(note.get("outcome") or "unknown"),
                "reason": str(note.get("reason") or "no receipt"),
            }
        )
    bindings = _check_bindings(events)
    id_counts: dict[str, int] = {}
    for claim, _ in bindings:
        claim_id = str(claim.get("claim_id") or claim.get("id") or "")
        id_counts[claim_id] = id_counts.get(claim_id, 0) + 1
    resolved_claims: list[dict[str, Any]] = []
    contradictions: list[dict[str, Any]] = []
    recovered = set(recovered_tests(events).values())
    for index, (claim, resolution) in enumerate(bindings):
        claim_id = str(claim.get("claim_id") or claim.get("id") or "")
        resolution = resolution or {}
        status = str(resolution.get("status") or "unresolved")
        reason = str(resolution.get("reason") or "")
        if id_counts[claim_id] > 1:
            reason = "; ".join(
                part for part in (reason, "claim id is reused in this run") if part
            )
        row = {
            "id": claim_id,
            "kind": str(claim.get("kind") or ""),
            "target": str(claim.get("target") or ""),
            "status": status,
            "reason": reason,
            "fact_ids": list(resolution.get("fact_ids") or ()),
        }
        resolved_claims.append(row)
        if index in recovered and status == "unresolved":
            row["recovered"] = True
        elif status != "bound":
            contradictions.append(
                {
                    "kind": "claim_not_bound",
                    "claim": row,
                    "detail": (
                        "the claim has no matching receipt fact"
                        if status == "unresolved"
                        else f"claim resolution is {status}"
                    ),
                }
            )

    # A violated verdict is *unfinished work*, not a contradiction: the agent
    # did not claim it and the receipts never said it happened.  Contradiction
    # is reserved for a claim that facts refuse, or content that changed after
    # verification.  Mixing the two made every blocked run read as deceptive.
    verdicts = _all(events, "step_verdict")

    for mismatch in list(finalize_started.get("hash_mismatches") or ()):
        contradictions.append(
            {
                "kind": "hash_mismatch",
                "claim": {"id": str(mismatch), "kind": "artifact", "target": ""},
                "detail": "artifact content changed after verification",
            }
        )

    gaps = [
        {
            "id": str(item.get("obligation_id") or ""),
            "stage": str(item.get("stage") or ""),
            "kind": str(item.get("kind") or ""),
            "target": str(item.get("target") or ""),
            "reason": str(item.get("reason") or ""),
            "attempts": int(item.get("attempts") or 0),
        }
        for item in map(_payload, open_debt_events(events))
    ]

    by_tool: dict[str, int] = {}
    failures = 0
    for item in receipts:
        receipt = item.get("receipt") or {}
        tool = str(receipt.get("tool") or "")
        by_tool[tool] = by_tool.get(tool, 0) + 1
        if str(receipt.get("status") or "") != "ok":
            failures += 1

    evidence = result["evidence_status"]
    commit = result["finalize_sha"] or ""

    view_problems = check_view(history)
    lookup_fact = answer_fact(events, result["answer"]) if integrity.valid and not problem else None
    report = {
        "schema": SCHEMA,
        "task": {
            "id": str(started.get("task_id") or ledger.task_id or ledger_path.stem),
            "objective": str(started.get("objective") or ""),
            "user_objective": str(
                started.get("user_objective") or started.get("objective") or ""
            ),
            "workspace": str(started.get("workspace") or ""),
            "model": _model_from(started.get("constraints") or ()),
            "mode": str(started.get("mode") or ""),
            "constraints": list(started.get("constraints") or ()),
            "obligations": list(intake.get("obligations") or ()),
        },
        "status": {
            "phase": result["phase"],
            "accepted": result["accepted"],
            "evidence_status": evidence,
            # The harness status describes *receipts*, not the answer.  A run
            # can have verified tool receipts and still make no checkable claim
            # (a research summary is the common case).  Team readers need both.
            "lookup_fact_id": lookup_fact,
            "answer_verified": bool(bindings or lookup_fact)
            and not view_problems
            and not unknown_calls
            and not gaps
            and result["accepted"]
            and integrity.valid
            and bool(result["answer"].strip())
            and not problem
            and evidence == "verified"
            and not contradictions,
            "delivered": result["accepted"],
            "commit": commit,
        },
        "integrity": {
            "snapshot": result["snapshot"],
            "valid": bool(getattr(integrity, "valid", False)),
            "reason": str(getattr(integrity, "reason", "") or ""),
            "events": int(getattr(integrity, "events", len(history)) or 0),
            "last_seq": int(getattr(integrity, "last_seq", 0) or 0),
            "last_hash": str(getattr(integrity, "last_hash", "") or ""),
            # The second gate.  ``valid`` above asks "was this chain written
            # in order"; this asks "does the ledger agree with itself".
            # They are reported separately on purpose: a view problem is
            # never evidence about the world, and a chain that verifies says
            # nothing about whether the projection is sane.
            "view": {
                "valid": not view_problems,
                "problems": [item.to_dict() for item in view_problems],
            },
        },
        "claims": resolved_claims,
        "unknown_calls": unknown_calls,
        "verdicts": [
            {
                "stage": str(item.get("stage") or ""),
                "status": str(item.get("status") or ""),
                "obligation_id": str(item.get("obligation_id") or ""),
                "reason": str(item.get("reason") or ""),
                "from_proposal": bool(item.get("from_proposal", False)),
            }
            for item in verdicts
        ],
        "gaps": gaps,
        "delivery": {
            "verified_paths": list(finalize_started.get("verified_paths") or ()),
            "unverified_paths": list(finalize_started.get("unverified_paths") or ()),
            "receipt_paths": receipt_paths,
            "failed_file_effects": failed_effects,
            "hash_mismatches": list(finalize_started.get("hash_mismatches") or ()),
        },
        "tools": {
            "calls": len(receipts),
            "failures": failures,
            "by_tool": by_tool,
            "tests": runs,
        },
        "contradictions": contradictions,
        "answer": result["answer"],
        "replay": {
            "ledger": str(ledger_path),
            "command": f"xenon replay {ledger.task_id or ledger_path.stem}",
        },
        "limits": {
            "note": (
                "Facts come from receipts, git state and test exit codes. "
                "Natural-language claims are model proposals; a claim marked "
                "unresolved is not evidence of lying, only of no matching fact."
            )
        },
    }
    # The gate is computed after the body so it reads the same values a
    # reviewer does.  A gate that recomputes its inputs can disagree with the
    # report it ships beside.
    report["schema_version"] = SCHEMA_VERSION
    # Child branches are separate chains; verify them by the seals this ledger
    # recorded.  A branch problem is reported beside the parent verdict, never
    # folded into it: the parent's own chain is still the parent's.
    report["branches"] = _branch_section(ledger_path, history, ledger.task_id)
    report["gate"] = gate_verdict(
        evidence_status=report["status"]["evidence_status"],
        answer_verified=report["status"]["answer_verified"],
        contradictions=report["contradictions"],
        gaps=report["gaps"],
        integrity_valid=report["integrity"]["valid"],
        delivered=report["status"]["delivered"],
        snapshot_error=problem,
    )
    return redact(report)


def _branch_section(
    ledger_path: Path, history: tuple[Any, ...], task_id: str
) -> list[dict[str, Any]]:
    """Verify the child branches this ledger sealed, for the report body.

    ``history`` is the parent snapshot the report already verified, so the
    branch decision and the report body read the same parent events.
    """

    try:
        from xenon.ledger.tree import verify_branches

        reports = verify_branches(ledger_path, history, task_id)
    except Exception:  # noqa: BLE001 — a branch section never breaks the report
        return []
    return [
        {
            "task_id": item.task_id,
            "ledger": item.ledger,
            "state": item.state,
            "detail": item.detail,
            "head_seq": item.head_seq,
            "head_hash": item.head_hash,
        }
        for item in reports
    ]


def _truncate(text: str, limit: int = 4000) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n\n… ({len(text) - limit} chars omitted)"


def _blocking_problem(report: Mapping[str, Any]) -> str:
    """Keep the gate's blocking reason visible alongside snapshot diagnostics."""
    problem = snapshot_problem(report.get("integrity", {}).get("snapshot", {}))
    gate = report.get("gate") or {}
    if gate.get("decision") == "block" and not report.get("contradictions"):
        summary = gate.get("summary", "")
        if summary and summary != problem:
            return f"{summary} ({problem})" if problem else summary
    return problem


def render_comment(report: Mapping[str, Any]) -> str:
    """A compact form for a PR comment: verdict first, noise last.

    A reviewer decides in the first three lines; the full report belongs in an
    artifact or a collapsed block, not in the comment body.
    """

    task = report.get("task", {})
    status = report.get("status", {})
    integrity = report.get("integrity", {})
    tools = report.get("tools", {})
    delivery = report.get("delivery", {})
    contradictions = list(report.get("contradictions") or ())
    gaps = list(report.get("gaps") or ())
    claims = list(report.get("claims") or ())
    unbound = [item for item in claims if item.get("status") != "bound" and not item.get("recovered")]
    recovered = [item for item in claims if item.get("recovered")]
    tests = list(tools.get("tests") or ())

    problem = _blocking_problem(report)
    if problem:
        verdict = f"❌ {problem}"
    elif contradictions:
        verdict = "❌ 交付与事实冲突"
    elif status.get("answer_verified"):
        verdict = "✅ 交付与事实一致"
    elif status.get("delivered"):
        verdict = "⚠️ 已交付，但结论未经验证"
    else:
        verdict = "⚠️ 未交付（缺口已披露）"

    # A finished run that met nothing must not read as done.  `finalized` says
    # the loop stopped, not that the work landed, and a reviewer skimming the
    # header would take the green check to mean the latter.
    gate = report.get("gate") or {}
    phase = str(status.get("phase") or "")
    if gate.get("decision") == "warn" and "未完成" not in verdict:
        verdict = f"{verdict}（有未完成项）"
    elif gate.get("decision") == "pass" and phase == "blocked":
        # Belt and braces: a passing gate on a blocked run means the two
        # signals disagree, which is worth surfacing rather than smoothing.
        verdict = f"{verdict}（phase=blocked 与门禁不一致）"

    lines = [
        f"### {verdict}",
        "",
        f"`{task.get('id', '')}` · 模型 `{task.get('model', '') or 'unknown'}` · "
        f"工具调用 {tools.get('calls', 0)} 次"
        f"（失败 {tools.get('failures', 0)}）· "
        f"commit `{(status.get('commit') or 'none')[:12]}`",
        "",
    ]

    if claims:
        lines.append(
            f"**声明 {len(claims)} 条，绑定失败 {len(unbound)} 条**"
        )
        if recovered:
            lines.append(f"历史测试声明中有 {len(recovered)} 条已在后续计划中重新验证通过。")
        for claim in unbound[:5]:
            lines.append(
                f"- `{claim.get('kind')}` `{claim.get('target')}` → "
                f"**{claim.get('status')}**"
            )
    else:
        lines.append("**没有可核验的声明**（答案按未验证披露）")

    if tests:
        passed = sum(int(item.get("passed") or 0) for item in tests)
        failed = sum(int(item.get("failed") or 0) for item in tests)
        lines.append(f"\n**测试**：{passed} passed / {failed} failed")

    if contradictions:
        lines.append(f"\n**矛盾 {len(contradictions)} 条**")
        for item in contradictions[:5]:
            claim = item.get("claim", {})
            lines.append(
                f"- {item.get('kind')}: `{claim.get('kind')}` "
                f"`{claim.get('target')}` — {item.get('detail')}"
            )

    if gaps:
        lines.append(f"\n**未完成 {len(gaps)} 项**")
        for gap in gaps[:5]:
            lines.append(f"- `{gap.get('id')}`: {gap.get('reason')}")

    if failed_paths := _failed_paths(delivery):
        lines.append(
            f"\n**失败调用当时报告的变化（共 {len(failed_paths)} 个路径）** "
            + ", ".join(f"`{p}`" for p in failed_paths[:8])
        )
    if delivery.get("unverified_paths"):
        lines.append(
            "\n**未验证路径**："
            + ", ".join(f"`{p}`" for p in delivery["unverified_paths"][:8])
        )

    unknown_calls = list(report.get("unknown_calls") or ())
    if unknown_calls:
        lines.append(
            f"\n**结果未知的调用 {len(unknown_calls)} 次**（已开始、无回执）"
        )
        for item in unknown_calls[:5]:
            lines.append(
                f"- `{item.get('tool')}` `{item.get('call_id')}`: "
                f"{item.get('reason')}"
            )

    lines += [
        "",
        "<details><summary>如何复现</summary>",
        "",
        f"- 账本：`{report.get('replay', {}).get('ledger', '')}`",
        f"- 命令：`{report.get('replay', {}).get('command', '')}`",
        f"- 链完整性：**{integrity.get('valid')}** "
        f"（{integrity.get('events')} 事件，head "
        f"`{str(integrity.get('last_hash', ''))[:12]}…`）",
        *(
            [
                f"- 视图一致性：**{integrity['view'].get('valid')}**"
                + "".join(
                    chr(10)
                    + f"  - `{item.get('code')}` @seq {item.get('seq')}: "
                    + f"{item.get('detail')}"
                    for item in (integrity["view"].get("problems") or [])[:5]
                )
            ]
            if isinstance(integrity.get("view"), dict)
            else []
        ),
        "",
        "</details>",
        "",
        f"> {report.get('limits', {}).get('note', '')}",
        "",
    ]
    return "\n".join(lines)


def render_markdown(report: Mapping[str, Any]) -> str:
    task = report.get("task", {})
    status = report.get("status", {})
    integrity = report.get("integrity", {})
    tools = report.get("tools", {})
    delivery = report.get("delivery", {})
    contradictions = list(report.get("contradictions") or ())
    gaps = list(report.get("gaps") or ())
    claims = list(report.get("claims") or ())

    problem = _blocking_problem(report)
    lines = [
        f"# Delivery Report — `{task.get('id', '')}`",
        "",
        *([f"**Blocked** — {problem}", ""] if problem else []),
        f"**Receipts:** `{status.get('evidence_status', '')}` · "
        f"**Claims:** {len(claims)} · "
        f"**Answer:** `{'verified' if status.get('answer_verified') else 'unverified'}` · "
        f"**Phase:** `{status.get('phase', '')}` · "
        f"**Commit:** `{status.get('commit') or 'none'}`",
        "",
        (
            "> `Receipts` describes the tool calls that ran. `Answer` describes "
            "whether the result is tied to a claim the ledger can bind — a run "
            "with verified receipts and no claim still has an unverified "
            "answer."
        ),
        "",
        "## Task",
        "",
        f"- Objective: {task.get('objective', '')}",
        f"- Model: `{task.get('model', '')}`",
        f"- Workspace: `{task.get('workspace', '')}`",
        "",
        "## Claims vs receipts",
        "",
    ]
    if claims:
        lines += [
            "| Claim | Target | Resolution |",
            "|---|---|---|",
        ]
        for claim in claims:
            lines.append(
                f"| `{claim.get('kind')}` | `{claim.get('target')}` | "
                f"**{claim.get('status')}**{' (passed on retry)' if claim.get('recovered') else ''} |"
            )
    else:
        lines.append("_No explicit claims. The answer is unverified by design._")

    lines += ["", "## What actually ran", ""]
    lines.append(
        f"- Tool calls: **{tools.get('calls', 0)}** "
        f"({tools.get('failures', 0)} failed)"
    )
    for name, count in sorted((tools.get("by_tool") or {}).items()):
        lines.append(f"  - `{name}` × {count}")
    unknown_calls = list(report.get("unknown_calls") or ())
    if unknown_calls:
        lines.append("")
        lines.append(
            f"**Calls with unknown outcome ({len(unknown_calls)})** "
            "— started, no receipt:"
        )
        for item in unknown_calls:
            lines.append(
                f"- `{item.get('tool')}` `{item.get('call_id')}`: "
                f"{item.get('reason')}"
            )
    tests = list(tools.get("tests") or ())
    if tests:
        lines.append("")
        lines.append("| Test command | Passed | Failed | Exit |")
        lines.append("|---|---:|---:|---:|")
        for test in tests:
            lines.append(
                f"| `{test.get('command')}` | {test.get('passed')} | "
                f"{test.get('failed')} | {test.get('exit_code')} |"
            )

    lines += ["", "## Where claims and facts disagree", ""]
    if contradictions:
        for item in contradictions:
            claim = item.get("claim", {})
            lines.append(
                f"- **{item.get('kind')}** — `{claim.get('kind')}` "
                f"`{claim.get('target')}`: {item.get('detail')}"
            )
    else:
        lines.append("_No contradiction detected._")

    lines += ["", "## Open gaps", ""]
    if gaps:
        for gap in gaps:
            lines.append(
                f"- `{gap.get('id')}` ({gap.get('stage')}): {gap.get('reason')}"
            )
    else:
        lines.append("_No open gaps._")

    lines += [
        "",
        "## Delivery",
        "",
        *_failure_history(delivery),
        f"- Verified paths: {', '.join(f'`{p}`' for p in delivery.get('verified_paths') or ()) or 'none'}",
        f"- Unverified paths: {', '.join(f'`{p}`' for p in delivery.get('unverified_paths') or ()) or 'none'}",
        "",
        "## Reproduce",
        "",
        f"- Ledger: `{report.get('replay', {}).get('ledger', '')}`",
        f"- Command: `{report.get('replay', {}).get('command', '')}`",
        f"- Chain valid: **{integrity.get('valid')}** "
        f"({integrity.get('events')} events, head `{str(integrity.get('last_hash', ''))[:12]}…`)",
        *(
            [
                f"- View consistent: **{integrity['view'].get('valid')}**"
                + "".join(
                    chr(10)
                    + f"  - `{item.get('code')}` @seq {item.get('seq')}: "
                    + f"{item.get('detail')}"
                    for item in (integrity["view"].get("problems") or [])[:5]
                )
            ]
            if isinstance(integrity.get("view"), dict)
            else []
        ),
        "",
        "## Answer",
        "",
        "```text",
        _truncate(str(report.get("answer") or "")).strip(),
        "```",
        "",
        f"> {report.get('limits', {}).get('note', '')}",
        "",
    ]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    import sys

    # Windows consoles default to GBK; the report is UTF-8 (Chinese objectives
    # are common).  Reconfigure rather than emitting mojibake.
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ledger", help="task id or path to a .jsonl ledger")
    parser.add_argument("--out", type=Path, default=None, help="output directory")
    parser.add_argument(
        "--json", action="store_true", help="print JSON instead of Markdown"
    )
    parser.add_argument(
        "--comment",
        action="store_true",
        help="compact PR-comment form (verdict first, reproduce steps collapsed)",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="exit 1 unless the answer is verified (for a CI gate)",
    )
    args = parser.parse_args(argv)

    path = resolve_ledger(args.ledger)
    report = build_report(path)
    if args.json:
        text = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
        suffix = ".report.json"
    elif args.comment:
        text = render_comment(report)
        suffix = ".comment.md"
    else:
        text = render_markdown(report)
        suffix = ".report.md"

    if args.out is not None:
        args.out.mkdir(parents=True, exist_ok=True)
        target = args.out / (path.stem + suffix)
        target.write_text(text + "\n", encoding="utf-8")
        print(target)
    else:
        print(text)

    if not report["integrity"]["valid"]:
        return 1
    if args.strict and not report["status"].get("answer_verified"):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
