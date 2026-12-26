"""Explicit, optionally durable observations of text and Python symbol claims."""

from __future__ import annotations

import hashlib
import uuid
from pathlib import Path
from typing import Any, Mapping

import xenon.kernel  # noqa: F401 — initialize kernel before ledger
from xenon.ledger.events import EventKind, EventSource
from xenon.ledger.store import Ledger
from xenon.mcp.checkpoint_history import (
    interval,
    pending_calls,
    transaction,
    workspace_id,
)
from xenon.mcp.symbols import sample_symbol, symbol_diff

MAX_BYTES = 2 * 1024 * 1024
# Upper bound on hit positions reported per file; beyond it, `truncated` is set.
MATCH_LINE_CAP = 32
MAX_PATHS = 16
MAX_EVENTS = 64
MAX_DURABLE_EVENTS = 512
MAX_ACTIVE = 8


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _observe(
    root: Path, claim: Mapping[str, Any], samples: dict[Path, bytes | None]
) -> dict:
    if not isinstance(claim, Mapping) or set(claim) not in (
        {"target", "expected_text"},
        {"target", "python_symbol"},
    ):
        raise ValueError(
            "checkpoint claims require target and either expected_text or python_symbol"
        )
    symbol = "python_symbol" in claim
    name, text = claim["target"], claim["python_symbol" if symbol else "expected_text"]
    if not isinstance(name, str) or not name.strip() or len(name) > 512:
        raise ValueError("expected a workspace-relative file name")
    if not isinstance(text, str) or not text or len(text) > 65536:
        raise ValueError("expected_text or python_symbol requires 1–65536 characters")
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
    if symbol:
        if path.suffix not in (".py", ".pyi"):
            raise ValueError("python_symbol requires a Python file")
        return dict(
            row,
            python_symbol=text,
            state="missing" if data is None else "file",
            sha256=_digest(data) if data is not None else None,
            **sample_symbol(data, text),
        )
    if data is None:
        return dict(
            row,
            state="missing",
            sha256=None,
            present=False,
            occurrences=0,
            match_lines=[],
        )
    # Report positions for bounded text diffs without retaining the source.
    count = data.count(needle)
    lines = []
    offset, line = 0, 1
    for _ in range(min(count, MATCH_LINE_CAP)):
        pos = data.index(needle, offset)
        line += data.count(b"\n", offset, pos)
        lines.append(line)
        offset = pos + len(needle)
        line += needle.count(b"\n")
    return dict(
        row,
        state="file",
        sha256=_digest(data),
        present=bool(count),
        occurrences=count,
        match_lines=lines,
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
        if "python_symbol" in new:
            diff = symbol_diff(old, new, index)
            if diff:
                change.setdefault("symbol_changes", []).append(diff)
            continue
        delta = new["occurrences"] - old["occurrences"]
        if old.get("match_lines") != new["match_lines"]:
            change.setdefault("match_locations", []).append(
                {
                    "claim_index": index,
                    "before": old.get("match_lines"),
                    "after": new["match_lines"],
                    "truncated": max(old["occurrences"], new["occurrences"])
                    > MATCH_LINE_CAP,
                }
            )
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

    def __init__(self, directory: str | None = None):
        self.active: dict[str, tuple[Path, Ledger]] = {}
        self.directory = Path(directory).expanduser().resolve() if directory else None

    def record(self, root: Path, args: Mapping[str, Any]) -> dict:
        action = args["checkpoint"]
        if action not in ("start", "observe", "before", "after", "finish", "replay"):
            raise ValueError("invalid checkpoint action")
        key = args.get("checkpoint_id")
        if action == "start":
            if "checkpoint_id" in args or len(self.active) >= MAX_ACTIVE:
                raise ValueError("start requires a free slot and no checkpoint_id")
            key = uuid.uuid4().hex
        if not isinstance(key, str):
            raise ValueError("unknown checkpoint_id")
        if self.directory:
            with transaction(
                self.directory, root, key, start=action == "start"
            ) as ledger:
                return self._record(root, args, ledger)
        if action == "start":
            ledger = Ledger.in_memory(key)
        elif key in self.active and self.active[key][0] == root:
            ledger = self.active[key][1]
        else:
            raise ValueError("unknown checkpoint_id for this workspace and server")
        result = self._record(root, args, ledger)
        if action == "finish":
            del self.active[key]
        elif action == "start":
            self.active[key] = (root, ledger)
        return result

    def _record(self, root, args, ledger):
        action = args["checkpoint"]
        history = list(ledger.read())
        if action == "replay":
            if set(args) - {"checkpoint", "checkpoint_id", "workspace"}:
                raise ValueError("replay takes only checkpoint_id and workspace")
            return self._report(history, True)
        if history and history[-1].payload["action"] == "finish":
            raise ValueError("checkpoint already finished")
        if set(args) - {
            "workspace",
            "checkpoint",
            "checkpoint_id",
            "claims",
            "operation",
            "outcome",
        }:
            raise ValueError("checkpoint cannot be combined with base or commands")
        claims = args["claims"]
        if len(claims) > MAX_PATHS:
            raise ValueError("at most 16 claims per checkpoint")
        if "outcome" in args and (
            action != "after" or args["outcome"] not in ("ok", "failed", "unknown")
        ):
            raise ValueError("outcome is only valid for after")
        operation = _operation(args)
        limit = MAX_DURABLE_EVENTS if self.directory else MAX_EVENTS
        window = interval(history, action, operation, limit)
        samples: dict[Path, bytes | None] = {}
        rows = [_observe(root, claim, samples) for claim in claims]

        def signature(items):
            return [
                (r["target"], r["expected_sha256"], "python_symbol" in r) for r in items
            ]

        targets = signature(rows)
        if len(set(targets)) != len(rows):
            raise ValueError("duplicate checkpoint claim")
        if history and targets != signature(history[0].payload["files"]):
            raise ValueError("repeat the same targets and checks in the same order")
        previous = history[-1].payload["files"] if history else rows
        event = ledger.append(
            EventKind.CONTENT_CHECKPOINT,
            EventSource.FILESYSTEM,
            {
                "action": action,
                "files": rows,
                "operation": operation,
                "changes": _changes(previous, rows),
                "workspace_id": workspace_id(root),
                "reported_outcome": args.get("outcome", "unknown")
                if action == "after"
                else None,
                **window,
            },
        )
        history.append(event)
        return self._report(history, action == "finish")

    def _report(self, history, full):
        event = history[-1]
        rows, initial = event.payload["files"], history[0].payload["files"]
        findings = []
        for index, row in enumerate(rows):
            seen = [e.seq for e in history if e.payload["files"][index]["present"]]
            findings.append(
                {
                    "target": row["target"],
                    "claim_index": index,
                    "present_at_start": initial[index]["present"],
                    "present_now": row["present"],
                    "present_at_sequences": seen,
                    "newly_present": initial[index]["present"] is False
                    and row["present"] is True,
                    "observed_then_absent": bool(seen) and row["present"] is False,
                }
            )
        modes = {
            "python_ast" if "python_symbol" in row else "literal_utf8" for row in rows
        }
        return {
            "checkpoint_id": event.task_id,
            "verification_scope": next(iter(modes)) if len(modes) == 1 else "mixed",
            "answer_verified": False,
            "behavior_verified": False,
            "durable": self.directory is not None,
            "finished": event.payload["action"] == "finish",
            "pending": list(pending_calls(history).values()),
            "findings": findings,
            "event": event.to_dict(),
            "timeline": [
                {
                    "seq": e.seq,
                    "ts": e.ts,
                    **{
                        k: v
                        for k, v in e.payload.items()
                        if k not in ("files", "workspace_id")
                    },
                }
                for e in history[1:]
            ]
            if full
            else [],
            "limits": "Sampled differences only. Roles and outcomes are caller reports. Overlapping operations cannot establish individual authorship.",
        }
