"""Pure ledger/v1 projections. The runtime selects evidence and appends events."""

from __future__ import annotations

from typing import Any, Literal, Sequence

from xenon.kernel.contracts import (
    AuditProposal,
    AuditReport,
    Claim,
    CoverageRow,
    Debt,
    GapProposal,
    PlanProposal,
    Resolution,
    StepContract,
    Verdict,
)


def step(step: StepContract, *, task_id: str = "") -> dict[str, Any]:
    intent = step.intent
    return {
        "step_id": step.id,
        "task": task_id,
        "kind": step.kind.value,
        "targets": list(step.targets),
        "depends_on": list(step.depends_on),
        "prefer": step.prefer,
        "intent": (
            None
            if intent is None
            else {
                "capability": intent.capability.value,
                "params": dict(intent.params),
                "targets": list(intent.targets),
                "prefer": intent.prefer,
            }
        ),
        "expects": [
            {
                "id": item.id,
                "kind": item.kind.value,
                "target": item.target,
                "expect": dict(item.expect),
                "since_seq": item.since_seq,
            }
            for item in step.expects
        ],
    }


def plan(proposal: PlanProposal, *, steps: Sequence[StepContract]) -> dict[str, Any]:
    """Record the steps after baselining their obligations for this run."""
    return {
        "analysis": getattr(proposal, "analysis", ""),
        "steps": [step(item) for item in steps],
    }


def resolution(resolution: Resolution) -> dict[str, Any]:
    return {
        "claim_id": resolution.claim_id,
        "status": resolution.status.value,
        "fact_ids": list(resolution.fact_ids),
        "reason": resolution.reason,
        "candidates": list(resolution.candidates),
    }


def claim(claim: Claim) -> dict[str, Any]:
    return {
        "claim_id": claim.id,
        "kind": claim.kind.value,
        "target": claim.target,
        "expect": dict(claim.expect),
        "source": claim.source.value,
        "since_seq": claim.since_seq,
    }


def verdict_payload(verdict: Verdict) -> dict[str, Any]:
    return {
        "obligation_id": verdict.obligation_id,
        "stage": verdict.stage.value,
        "status": verdict.status.value,
        "fact_ids": list(verdict.fact_ids),
        "reason": verdict.reason,
    }


def _coverage(rows: Sequence[CoverageRow]) -> list[dict[str, Any]]:
    return [
        {
            "obligation_id": row.obligation_id,
            "kind": row.kind.value,
            "target": row.target,
            "status": row.status.value,
            "fact_ids": list(row.fact_ids),
            "reason": row.reason,
            "next_action": row.next_action,
            "source": row.source,
        }
        for row in rows
    ]


def _gaps(gaps: Sequence[GapProposal]) -> list[dict[str, Any]]:
    return [
        {
            "obligation_id": gap.obligation_id,
            "reason": gap.reason,
            "next_action": gap.next_action,
        }
        for gap in gaps
    ]


def proposal(item: AuditProposal) -> dict[str, Any]:
    return {
        "status": "proposed",
        "coverage": [
            {
                "obligation_id": row.obligation_id,
                "artifact_paths": list(row.artifact_paths),
                "test_targets": list(row.test_targets),
                "rationale": row.rationale,
            }
            for row in item.coverage
        ],
        "gaps": _gaps(item.gaps),
        "rationale": item.rationale,
    }


def audit(
    scope: Literal["preflight", "final"],
    *,
    claims: list[dict[str, Any]],
    verdicts: list[dict[str, Any]],
    debt: Sequence[Debt],
    report: AuditReport | None = None,
    resolutions: Sequence[dict[str, Any]] = (),
) -> dict[str, Any]:
    """Preflight reports obligation verdicts. Final reports claim checks.

    Coverage and gaps always describe obligations. Only the final event
    includes resolutions, even when there are no claims.
    """
    row = {
        "scope": scope,
        "claims": claims,
        "verdicts": verdicts,
        "coverage": _coverage(report.coverage) if report else [],
        "gaps": _gaps(report.gaps) if report else [],
        "debt": [item.obligation.id for item in debt],
    }
    if scope == "final":
        row["resolutions"] = list(resolutions)
    return row
