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
        return dict(row, state="missing", sha256=None, present=False)
    return dict(row, state="file", sha256=_digest(data), present=needle in data)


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


class Checkpoints:
    """One writer per stdio server. No file bodies or model verdicts in the ledger."""

    def __init__(self):
        self.active: dict[str, tuple[Path, Ledger]] = {}

    def record(self, root: Path, args: Mapping[str, Any]) -> dict:
        if set(args) - {"workspace", "checkpoint", "checkpoint_id", "claims"}:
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
        event = ledger.append(
            EventKind.CONTENT_CHECKPOINT,
            EventSource.FILESYSTEM,
            {"action": action, "files": rows},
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
            "limits": "Samples only. No authorship, intent or behavior inferred.",
        }
