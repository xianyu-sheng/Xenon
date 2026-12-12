"""Explicit, process-local observations of a fixed set of literal text claims."""

from __future__ import annotations

import hashlib
import uuid
from pathlib import Path
from typing import Any, Mapping

import xenon.kernel  # noqa: F401 — initialize kernel before ledger
from xenon.ledger.events import EventKind, EventSource
from xenon.ledger.store import Ledger

MAX_BYTES = 2 * 1024 * 1024
MAX_PATHS = 16
MAX_EVENTS = 64
MAX_ACTIVE = 8


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _observe(
    root: Path, claim: Mapping[str, Any], samples: dict[Path, bytes | None]
) -> dict:
    if not isinstance(claim, Mapping) or set(claim) != {"target", "expected_text"}:
        raise ValueError("checkpoint claims require only target and expected_text")
    name, text = claim["target"], claim["expected_text"]
    if not isinstance(name, str) or not name.strip() or len(name) > 512:
        raise ValueError("expected a workspace-relative file name")
    if not isinstance(text, str) or not text or len(text) > 65536:
        raise ValueError("expected_text requires 1–65536 characters")
    relative = Path(name)
    if relative.anchor or not relative.parts or ".." in relative.parts:
        raise ValueError("target must be workspace-relative")
    path = root
    for part in relative.parts:
        path /= part
        if path.is_symlink():
            raise ValueError("checkpoint does not follow symlinks")
    if not path.resolve().is_relative_to(root):
        raise ValueError("target outside workspace")
    needle = text.encode()
    row = {"target": relative.as_posix(), "expected_sha256": _digest(needle)}
    if path not in samples:
        samples[path] = _sample(path)
    data = samples[path]
    if data is None:
        return dict(row, state="missing", sha256=None, present=False, occurrences=0)
    count = data.count(needle)
    return dict(
        row, state="file", sha256=_digest(data), present=bool(count), occurrences=count
    )


def _sample(path: Path) -> bytes | None:
    try:
        path.stat()
    except FileNotFoundError:
        return None
    if not path.is_file():
        raise ValueError("expected a regular file")
    with path.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES or b"\x00" in data:
        raise ValueError("checkpoint requires a UTF-8 text file up to 2 MiB")
    data.decode("utf-8")
    return data


def _operation(args: Mapping[str, Any]) -> dict[str, str] | None:
    """Keep caller-supplied attribution separate from observed changes."""
    if "operation" not in args:
        return None
    raw = args["operation"]
    if (
        args["checkpoint"] == "start"
        or not isinstance(raw, Mapping)
        or set(raw) != {"reported_actor", "tool", "call_id"}
    ):
        raise ValueError(
            "operation requires reported_actor, tool and call_id after start"
        )
    if any(
        not isinstance(v, str) or not v.strip() or not v.isprintable() or len(v) > 128
        for v in raw.values()
    ):
        raise ValueError("operation fields require 1–128 printable characters")
    return dict(raw)


def _changes(before: list[dict], after: list[dict]) -> list[dict]:
    """Compare adjacent observations, including duplicates and file-only edits."""
    files = {}
    for index, (old, new) in enumerate(zip(before, after, strict=True)):
        if old["sha256"] == new["sha256"]:
            continue
        if old["state"] == "missing":
            kind = "created"
        elif new["state"] == "missing":
            kind = "deleted"
        else:
            kind = "modified"
        change = files.setdefault(
            new["target"],
            {"target": new["target"], "file_change": kind, "text_changes": []},
        )
        delta = new["occurrences"] - old["occurrences"]
        if delta:
            change["text_changes"].append(
                {
                    "claim_index": index,
                    "action": "add" if delta > 0 else "delete",
                    "count": abs(delta),
                }
            )
    return list(files.values())


class Checkpoints:
    """One writer per stdio server. No file bodies or model verdicts in the ledger."""

    def __init__(self):
        self.active: dict[str, tuple[Path, Ledger]] = {}

    def record(self, root: Path, args: Mapping[str, Any]) -> dict:
        if set(args) - {
            "workspace",
            "checkpoint",
            "checkpoint_id",
            "claims",
            "operation",
        }:
            raise ValueError("checkpoint cannot be combined with base or commands")
        action = args["checkpoint"]
        claims = args["claims"]
        if len(claims) > MAX_PATHS:
            raise ValueError("at most 16 claims per checkpoint")
        if action == "start":
            if "checkpoint_id" in args or len(self.active) >= MAX_ACTIVE:
                raise ValueError("start requires a free slot and no checkpoint_id")
            key = uuid.uuid4().hex
            ledger = Ledger.in_memory(key)
        elif action in ("observe", "finish"):
            key = args.get("checkpoint_id")
            if (
                not isinstance(key, str)
                or key not in self.active
                or self.active[key][0] != root
            ):
                raise ValueError("unknown checkpoint_id for this workspace and server")
            ledger = self.active[key][1]
            if action == "observe" and ledger.watermark() >= MAX_EVENTS - 1:
                raise ValueError("checkpoint limit reached, use finish")
        else:
            raise ValueError("checkpoint must be start, observe or finish")

        operation = _operation(args)
        samples: dict[Path, bytes | None] = {}
        rows = [_observe(root, claim, samples) for claim in claims]
        targets = [(r["target"], r["expected_sha256"]) for r in rows]
        if len(set(targets)) != len(rows):
            raise ValueError("duplicate checkpoint claim")
        history = list(ledger.read())
        initial = history[0].payload["files"] if history else rows
        if targets != [(r["target"], r["expected_sha256"]) for r in initial]:
            raise ValueError(
                "repeat the same targets and expected_text in the same order"
            )
        if operation and any(
            (e.payload["operation"] or {}).get("call_id") == operation["call_id"]
            for e in history
        ):
            raise ValueError("duplicate operation call_id in this checkpoint session")
        previous = history[-1].payload["files"] if history else rows
        event = ledger.append(
            EventKind.CONTENT_CHECKPOINT,
            EventSource.FILESYSTEM,
            {
                "action": action,
                "files": rows,
                "operation": operation,
                "changes": _changes(previous, rows),
            },
        )
        history.append(event)
        if action == "finish":
            del self.active[key]
        else:
            self.active[key] = (root, ledger)
        findings = []
        for index, row in enumerate(rows):
            seen = [e.seq for e in history if e.payload["files"][index]["present"]]
            findings.append(
                {
                    "target": row["target"],
                    "present_at_start": initial[index]["present"],
                    "present_now": row["present"],
                    "present_at_sequences": seen,
                    "newly_present": not initial[index]["present"] and row["present"],
                    "observed_then_absent": bool(seen) and not row["present"],
                }
            )
        return {
            "checkpoint_id": key,
            "verification_scope": "literal_utf8",
            "answer_verified": False,
            "behavior_verified": False,
            "findings": findings,
            "event": event.to_dict(),
            "timeline": [
                {
                    "seq": e.seq,
                    "ts": e.ts,
                    "operation": e.payload["operation"],
                    "changes": e.payload["changes"],
                }
                for e in history[1:]
            ]
            if action == "finish"
            else [],
            "limits": "Sampled differences only. Actor, tool and call_id are caller reports. No authorship, intent or behavior inferred.",
        }
