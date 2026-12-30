"""Typed ledger events and content-addressed fact IDs.

The ledger is the only durable source of truth.  Events carry *facts* produced
by the gateway; claims and hypotheses are explicitly separate ID spaces so a
model proposal can never be mistaken for a fact.

This module is intentionally independent of the legacy engine.  It imports the
kernel contracts only.
"""

from __future__ import annotations

import copy
import hashlib
import hmac as hmac_lib
import json
from dataclasses import asdict, dataclass, is_dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Mapping

from xenon.kernel.contracts import (
    Effect,
    FsDelete,
    FsWrite,
    NetworkFact,
    Opaque,
    ReadFact,
    SearchFact,
    TestRun,
    ToolDiscovery,
    ToolReceipt,
    VcsCommit,
    VcsPush,
    WorkspaceProbe,
)

SCHEMA_VERSION = "ledger/v1"
# Content checkpoints retain at most this many hit positions per claim.
MATCH_LINE_CAP = 32


class EventKind(str, Enum):
    TASK_STARTED = "task_started"
    INTAKE_RECORDED = "intake_recorded"
    PLAN_PROPOSED = "plan_proposed"
    PLAN_ACCEPTED = "plan_accepted"
    PLAN_UPDATED = "plan_updated"
    PLAN_APPROVED = "plan_approved"
    #: The REPL's plan decision when it was *not* approved: the plan-only ledger
    #: stays in PLANNED and execution is refused.  Symmetric with PLAN_APPROVED,
    #: which resume_planned appends for an approved resume.
    PLAN_REJECTED = "plan_rejected"
    STEP_STARTED = "step_started"
    STEP_VERDICT = "step_verdict"
    STEP_VERIFIED = "step_verified"
    STEP_CLOSED = "step_closed"
    #: Written immediately before a tool call is dispatched, with the id the
    #: receipt will carry.  A ``TOOL_STARTED`` with no matching receipt is how a
    #: crash is localized to one invocation.
    TOOL_STARTED = "tool_started"
    TOOL_RECEIPT = "tool_receipt"
    REGRESSION = "regression"
    #: "No receipt": the call may or may not have run.  Never replayed
    #: automatically; the unknown outcome is visible and opens a debt.
    TOOL_INTERRUPTED = "tool_interrupted"
    #: A window the tee could not record (Xenon unreachable, adapter spool
    #: overflow).  Written after the fact, so "nothing recorded" can never be
    #: read as "nothing happened" (#496).
    TRACE_GAP = "trace_gap"
    CLAIM_PROPOSED = "claim_proposed"
    CLAIM_RESOLVED = "claim_resolved"
    DEBT_OPENED = "debt_opened"
    DEBT_CLOSED = "debt_closed"
    DEBT_ACCEPTED = "debt_accepted"
    AUDIT_PROPOSED = "audit_proposed"
    AUDIT_REPORTED = "audit_reported"
    DELIVERY_ATTEMPTED = "delivery_attempted"
    DELIVERED = "delivered"
    FINALIZE_STARTED = "finalize_started"
    FINALIZED = "finalized"
    STATE_TRANSITION = "state_transition"
    CONTEXT_COMPACTED = "context_compacted"
    # The LLM half of the dual-summary fold (design doc §13 decision 1):
    # a model-generated narrative of the events folded at CONTEXT_COMPACTED.
    # Append-only at the tail, hash-chained; it compresses, never asserts new
    # facts — the deterministic digest stays the fact backbone.
    CONTEXT_SUMMARY = "context_summary"
    # The lightweight intent classification that decided chat vs task (and the
    # authorization level) for this turn.  The design doc promised this event;
    # until 2026-11-11 the classifier ran but its result was never recorded.
    INTENT_CLASSIFIED = "intent_classified"
    # A previous process left a half-written line.  The complete prefix is
    # kept, the broken tail is quarantined, and this event says so — a repair
    # must be visible in the record, not just on disk.
    LEDGER_REPAIRED = "ledger_repaired"
    SESSION_CONTEXT = "session_context"
    CONTENT_CHECKPOINT = "content_checkpoint"
    WORKSPACE_PROBED = "workspace_probed"
    # The tree the task runs against, recorded once so a replay can answer
    # "what did the model see?" without reading the current disk.
    WORKSPACE_LAYOUT = "workspace_layout"
    MODEL_USAGE = "model_usage"
    THOUGHT = "thought"
    # The model asked the harness for state it is not shipped every turn
    # (phase, budget, debt, the plan, earlier events).  Recorded so the query
    # is auditable, but it is not a turn to answer: its reply is rendered
    # beside the turn, not as the turn.  Treating it as a thought made the
    # model read its own echo back and lose the tool receipt it had just
    # earned -- a real run re-ran passing tests until the budget ran out.
    STATE_READ = "state_read"
    REFLECTION_PROPOSED = "reflection_proposed"
    STEP_EXPLORED = "step_explored"
    PLAN_REVIEWED = "plan_reviewed"
    POLICY_DECISION = "policy_decision"
    CONTROL_DECISION = "control_decision"
    BINDING_FAILED = "binding_failed"
    USER_QUESTION = "user_question"
    USER_INPUT = "user_input"
    USER_APPROVAL = "user_approval"
    # Legacy: grants are memory-only since design doc §9, so nothing appends
    # this any more.  The value stays because removing it makes every ledger
    # that contains one fail to load (``Event.from_dict`` raises on an unknown
    # kind, and 217 ledgers on this machine already carry it).
    GRANT_ADDED = "grant_added"
    GRANT_REVOKED = "grant_revoked"
    # Evidence-gated lessons (docs/design/self-evolution.md).  A lesson is
    # proposed by a harness judgment, stored as a visible artifact, applied to
    # the next same-fingerprint task, and retired when recurrences prove it
    # wrong.  Events make the whole chain replayable.
    LESSON_PROPOSED = "lesson_proposed"
    LESSON_STORED = "lesson_stored"
    LESSON_APPLIED = "lesson_applied"
    LESSON_RETIRED = "lesson_retired"
    # A deterministic summary of a failure family (self-evolution "总结").
    # Derived from stored lessons only; the message names the structural
    # shape and how many failures it covers.
    LESSON_CLUSTERED = "lesson_clustered"
    # A rule was applied and its failure did not recur: its state moved
    # hypothesis -> active -> proven.  The evidence is the *absence* of a
    # same-shape failure in a ledger that applied it.
    LESSON_CONFIRMED = "lesson_confirmed"
    # A lesson was retired after recurring despite application.  That is not
    # a model failure any more: the harness's own mechanism is the thing to
    # fix.  The event is the design-debt record.
    DESIGN_DEBT_OPENED = "design_debt_opened"
    INTERRUPT = "interrupt"
    LEGACY_SESSION = "legacy_session"
    # A deterministic loop signal with its diagnosis (#369).  Unlike
    # POLICY_DECISION it is *educational*: the harness wrote it so the model
    # can see why the run is stuck and change its approach before the run is
    # killed.  The block, when it comes, is still a POLICY_DECISION.
    LOOP_DETECTED = "loop_detected"
    # The parent's record of one delegated run (section 7.1).  Written by the
    # parent, never the child: a child that is killed has no chance to write,
    # and even if it did, a record from an untrusted party cannot be evidence.
    # ``child_started`` is the anchor -- "I expected this to end" -- so an
    # unmatched start is itself a fact: the parent died mid-delegation.
    CHILD_STARTED = "child_started"
    CHILD_FINISHED = "child_finished"
    CHILD_INTERRUPTED = "child_interrupted"


class EventSource(str, Enum):
    USER = "user"
    LLM = "llm"
    TOOL = "tool"
    GATE = "gate"
    RUNTIME = "runtime"
    FILESYSTEM = "filesystem"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _json_default(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Path):
        return str(value)
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    raise TypeError(f"not JSON serializable: {type(value).__name__}")


def canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=_json_default,
    )


def canonical_digest(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _content_id(prefix: str, value: Any) -> str:
    return f"{prefix}-{canonical_digest(value)[:16]}"


def fact_id(value: Any) -> str:
    """Content-addressed ID for a gateway fact (an effect)."""

    return _content_id("fact", value)


def claim_id(value: Any) -> str:
    """Content-addressed ID for a model/user proposal.  Never a fact ID."""

    return _content_id("claim", value)


def hypothesis_id(value: Any) -> str:
    return _content_id("hyp", value)


def effect_to_payload(effect: Effect) -> dict[str, Any]:
    if isinstance(effect, FsWrite):
        return {
            "type": "fs_write",
            "paths": list(effect.paths),
            "hashes": dict(effect.hashes),
            "changed": effect.changed,
            "created_paths": list(effect.created_paths),
        }
    if isinstance(effect, WorkspaceProbe):
        return {
            "type": "workspace_probe",
            "dirty_paths": list(effect.dirty_paths),
            "verified_paths": list(effect.verified_paths),
            "head": effect.head,
            "baseline_paths": list(effect.baseline_paths),
            **({"file_states": dict(effect.file_states)} if effect.file_states else {}),
            **({} if effect.vcs_available else {"vcs_available": False}),
            "created_paths": list(effect.created_paths),
        }
    if isinstance(effect, FsDelete):
        return {
            "type": "fs_delete",
            "paths": list(effect.paths),
            "changed": effect.changed,
        }
    if isinstance(effect, TestRun):
        return {
            "type": "test_run",
            **({"revision": effect.revision} if effect.revision else {}),
            **({"cases": [list(pair) for pair in effect.cases],
                "case_coverage": effect.case_coverage} if effect.case_coverage != "unavailable" else {}),
            "target": effect.target,
            "framework": effect.framework,
            "tests_run": effect.tests_run,
            "passed": effect.passed,
            "failed": effect.failed,
            "errors": effect.errors,
            "skipped": effect.skipped,
            **({"deselected": effect.deselected} if effect.deselected else {}),
            **({"xfailed": effect.xfailed} if effect.xfailed else {}),
            **({"xpassed": effect.xpassed} if effect.xpassed else {}),
            "exit_code": effect.exit_code,
            "command": effect.command,
        }
    if isinstance(effect, VcsCommit):
        return {
            "type": "vcs_commit",
            "sha": effect.sha,
            "branch": effect.branch,
            "files": list(effect.files),
        }
    if isinstance(effect, VcsPush):
        return {
            "type": "vcs_push",
            "remote": effect.remote,
            "branch": effect.branch,
            "sha": effect.sha,
        }
    if isinstance(effect, ReadFact):
        return {
            "type": "read",
            "path": effect.path,
            "content_hash": effect.content_hash,
            "content": effect.content,
        }
    if isinstance(effect, SearchFact):
        return {
            "type": "search",
            "query": effect.query,
            "path": effect.path,
            "matches": [dict(item) for item in effect.matches],
            "count": effect.count,
            "truncated": effect.truncated,
            "scanned": effect.scanned,
            "note": effect.note,
        }
    if isinstance(effect, NetworkFact):
        return {
            "type": "network",
            "url": effect.url,
            "status": effect.status,
            "content": effect.content,
        }
    if isinstance(effect, Opaque):
        return {
            "type": "opaque",
            "command": effect.command,
            "exit_code": effect.exit_code,
            "workspace_delta": list(effect.workspace_delta),
        }
    if isinstance(effect, ToolDiscovery):
        return {
            "type": "tool_discovery",
            "matches": [dict(item) for item in effect.matches],
            "count": effect.count,
            "truncated": effect.truncated,
            "note": effect.note,
        }
    raise TypeError(f"unknown effect: {type(effect).__name__}")


def effect_from_payload(data: Mapping[str, Any]) -> Effect:
    kind = data.get("type")
    if kind == "fs_write":
        return FsWrite(
            paths=tuple(data.get("paths") or ()),
            hashes=dict(data.get("hashes") or {}),
            changed=bool(data.get("changed", True)),
            created_paths=tuple(data.get("created_paths") or ()),
        )
    if kind == "workspace_probe":
        return WorkspaceProbe(
            dirty_paths=tuple(data.get("dirty_paths") or ()),
            verified_paths=tuple(data.get("verified_paths") or ()),
            head=str(data.get("head") or ""),
            baseline_paths=tuple(data.get("baseline_paths") or ()),
            file_states=dict(data.get("file_states") or {}),
            vcs_available=data.get("vcs_available", True) is True,
            created_paths=tuple(data.get("created_paths") or ()),
        )
    if kind == "fs_delete":
        return FsDelete(
            paths=tuple(data.get("paths") or ()),
            changed=bool(data.get("changed", True)),
        )
    if kind == "test_run":
        return TestRun(
            target=str(data.get("target") or ""),
            framework=str(data.get("framework") or "pytest"),
            tests_run=int(data.get("tests_run") or 0),
            passed=int(data.get("passed") or 0),
            failed=int(data.get("failed") or 0),
            errors=int(data.get("errors") or 0),
            skipped=int(data.get("skipped") or 0),
            deselected=int(data.get("deselected") or 0),
            xfailed=int(data.get("xfailed") or 0),
            xpassed=int(data.get("xpassed") or 0),
            revision=str(data.get("revision") or ""),
            cases=tuple((node, outcome) for node, outcome in data.get("cases", ())),
            case_coverage=str(data.get("case_coverage") or "unavailable") if "cases" in data else "unavailable",
            exit_code=int(data.get("exit_code") or 0),
            command=str(data.get("command") or ""),
        )
    if kind == "vcs_commit":
        return VcsCommit(
            sha=str(data.get("sha") or ""),
            branch=str(data.get("branch") or ""),
            files=tuple(data.get("files") or ()),
        )
    if kind == "vcs_push":
        return VcsPush(
            remote=str(data.get("remote") or ""),
            branch=str(data.get("branch") or ""),
            sha=str(data.get("sha") or ""),
        )
    if kind == "read":
        return ReadFact(
            path=str(data.get("path") or ""),
            content_hash=str(data.get("content_hash") or ""),
            content=str(data.get("content") or ""),
        )
    if kind == "search":
        return SearchFact(
            query=str(data.get("query") or ""),
            path=str(data.get("path") or ""),
            matches=tuple(
                dict(item) for item in (data.get("matches") or ())
            ),
            count=int(data.get("count") or 0),
            truncated=bool(data.get("truncated", False)),
            scanned=int(data.get("scanned") or 0),
            note=str(data.get("note") or ""),
        )
    if kind == "network":
        return NetworkFact(
            url=str(data.get("url") or ""),
            status=int(data.get("status") or 0),
            content=str(data.get("content") or ""),
        )
    if kind == "opaque":
        return Opaque(
            command=str(data.get("command") or ""),
            exit_code=int(data.get("exit_code") or 0),
            workspace_delta=tuple(data.get("workspace_delta") or ()),
        )
    if kind == "tool_discovery":
        return ToolDiscovery(
            matches=tuple(
                dict(item) for item in (data.get("matches") or ())
            ),
            count=int(data.get("count") or 0),
            truncated=bool(data.get("truncated", False)),
            note=str(data.get("note") or ""),
        )
    raise ValueError(f"unknown effect payload: {kind!r}")


def receipt_to_payload(receipt: ToolReceipt) -> dict[str, Any]:
    return {
        "receipt_id": receipt.receipt_id,
        "call_id": receipt.call_id,
        "task_id": receipt.task_id,
        "step_id": receipt.step_id,
        "tool": receipt.tool,
        "status": receipt.status.value,
        "exit_code": receipt.exit_code,
        "effects": [effect_to_payload(effect) for effect in receipt.effects],
        "declared_effects": [item.value for item in receipt.declared_effects],
        "observed_effects": [item.value for item in receipt.observed_effects],
        "raw_ref": receipt.raw_ref,
        "error": receipt.error,
        "started_at": receipt.started_at,
        "ended_at": receipt.ended_at,
        "observation": receipt.observation,
        **({"preflight_failures": list(receipt.preflight_failures)}
           if receipt.preflight_failures else {}),
    }


def receipt_from_payload(data: Mapping[str, Any]) -> ToolReceipt:
    from xenon.kernel.contracts import EffectKind, ReceiptStatus

    return ToolReceipt(
        receipt_id=str(data.get("receipt_id") or ""),
        call_id=str(data.get("call_id") or ""),
        task_id=str(data.get("task_id") or ""),
        step_id=data.get("step_id"),
        tool=str(data.get("tool") or ""),
        status=ReceiptStatus(str(data.get("status") or "ok")),
        exit_code=data.get("exit_code"),
        effects=tuple(
            effect_from_payload(item) for item in (data.get("effects") or ())
        ),
        declared_effects=tuple(
            EffectKind(item) for item in (data.get("declared_effects") or ())
        ),
        observed_effects=tuple(
            EffectKind(item) for item in (data.get("observed_effects") or ())
        ),
        raw_ref=str(data.get("raw_ref") or ""),
        error=str(data.get("error") or ""),
        started_at=float(data.get("started_at") or 0.0),
        ended_at=float(data.get("ended_at") or 0.0),
        observation=str(data.get("observation") or ""),
        preflight_failures=tuple(
            path for path in data["preflight_failures"] if isinstance(path, str) and path
        ) if isinstance(data.get("preflight_failures"), list) else (),
    )


def receipt_fact_ids(receipt: ToolReceipt) -> tuple[str, ...]:
    return tuple(fact_id(effect_to_payload(effect)) for effect in receipt.effects)


def receipt_event_payload(receipt: ToolReceipt) -> dict[str, Any]:
    payload = receipt_to_payload(receipt)
    return {
        "receipt": payload,
        "fact_ids": [fact_id(effect) for effect in payload["effects"]],
    }


@dataclass(frozen=True, slots=True)
class Event:
    seq: int
    task_id: str
    kind: EventKind
    source: EventSource
    payload: Mapping[str, Any]
    step_id: str | None = None
    ts: str = ""
    prev_hash: str = ""
    hash: str = ""
    mac: str = ""
    schema_version: str = SCHEMA_VERSION

    @classmethod
    def create(
        cls,
        *,
        seq: int,
        task_id: str,
        kind: EventKind,
        source: EventSource,
        payload: Mapping[str, Any],
        step_id: str | None = None,
        prev_hash: str = "",
        ts: str | None = None,
        hmac_key: bytes | None = None,
    ) -> "Event":
        if not isinstance(payload, Mapping):
            raise TypeError("event payload must be a mapping")
        timestamp = ts or utc_now()
        frozen_payload = copy.deepcopy(dict(payload))
        body = {
            "seq": seq,
            "task_id": task_id,
            "step_id": step_id,
            "kind": kind.value,
            "source": source.value,
            "ts": timestamp,
            "schema_version": SCHEMA_VERSION,
            "payload": frozen_payload,
            "prev_hash": prev_hash,
        }
        digest = canonical_digest(body)
        mac = ""
        if hmac_key:
            mac = hmac_lib.new(
                hmac_key, digest.encode("utf-8"), hashlib.sha256
            ).hexdigest()
        return cls(
            seq=seq,
            task_id=task_id,
            kind=kind,
            source=source,
            payload=frozen_payload,
            step_id=step_id,
            ts=timestamp,
            prev_hash=prev_hash,
            hash=digest,
            mac=mac,
        )

    def _hash_body(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "task_id": self.task_id,
            "step_id": self.step_id,
            "kind": self.kind.value,
            "source": self.source.value,
            "ts": self.ts,
            "schema_version": self.schema_version,
            "payload": self.payload,
            "prev_hash": self.prev_hash,
        }

    def verify_hash(self) -> bool:
        return self.hash == canonical_digest(self._hash_body())

    def verify_mac(self, hmac_key: bytes) -> bool:
        expected = hmac_lib.new(
            hmac_key, self.hash.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        return hmac_lib.compare_digest(self.mac, expected)

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "task_id": self.task_id,
            "step_id": self.step_id,
            "kind": self.kind.value,
            "source": self.source.value,
            "ts": self.ts,
            "schema_version": self.schema_version,
            "payload": self.payload,
            "prev_hash": self.prev_hash,
            "hash": self.hash,
            "mac": self.mac,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Event":
        payload = data.get("payload") or {}
        if not isinstance(payload, Mapping):
            raise ValueError("event payload must be a mapping")
        return cls(
            seq=int(data["seq"]),
            task_id=str(data["task_id"]),
            kind=EventKind(data["kind"]),
            source=EventSource(data["source"]),
            payload=payload,
            step_id=data.get("step_id"),
            ts=str(data.get("ts") or ""),
            prev_hash=str(data.get("prev_hash") or ""),
            hash=str(data.get("hash") or ""),
            mac=str(data.get("mac") or ""),
            schema_version=str(data.get("schema_version") or SCHEMA_VERSION),
        )
