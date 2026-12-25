"""Pi's transcript adapter.

Pi publishes two shapes:

1. The session file (``~/.pi/agent/sessions/**/*.jsonl``) — a ``{"type":
   "session"}`` header, then ``{"type": "message", "message": {"role": …,
   "content": […]}}``; tool calls are ``content[].type == "toolCall"`` with
   ``id`` / ``name`` / ``arguments``, and each result comes back in a
   ``role: "toolResult"`` message carrying ``toolCallId`` and ``isError``.

2. The stdout stream (``agent/stdout.raw``, as harnesstax stores it) —
   ``message_start`` / ``message_update`` / ``tool_execution_start``
   (``toolName`` + ``args``, whole) / ``tool_execution_end`` (``isError``).
   Arguments stream in as deltas, but ``tool_execution_start`` carries them
   whole, so that is the one execution record that makes a claim.

A call the harness itself reported as failed is an attempt, not a claim.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable, Mapping

from xenon.external import (
    ClaimedChange,
    ClaimedCommand,
    ToolSemantics,
    TranscriptUnreadable,
    _iter_records,
    claims_from_invocations,
)

#: Pi's tool names, which are also its argument keys.  ``codemode`` is
#: deliberately absent: it runs a script that calls the *other* tools, so any
#: edit hiding inside it is invisible here — :meth:`PiAdapter.blind_spots` says
#: how many of those there were instead of pretending they do not exist.
_PI_SEMANTICS = ToolSemantics(
    write_tools=frozenset({"write", "edit"}),
    create_tools=frozenset({"write"}),
    path_keys=("path", "file_path"),
    command_tools={"bash": "command"},
)

#: The stdout-stream records that carry a whole tool call or its outcome.
_PI_EXECUTION_TYPES = frozenset({"tool_execution_start", "tool_execution_end"})


class PiAdapter:
    """Pi's session file and stdout stream (both share the same tool shapes)."""

    name = "pi"
    _SNIFF_LINES = 200

    def sniff(self, transcript: Path) -> bool:
        try:
            for index, event in enumerate(_iter_records(transcript)):
                if index >= self._SNIFF_LINES:
                    break
                if event.get("type") == "message":
                    message = event.get("message")
                    if isinstance(message, Mapping) and message.get("role"):
                        return True
                elif event.get("type") in _PI_EXECUTION_TYPES:
                    return True
        except TranscriptUnreadable:
            return False
        return False

    def read(
        self, transcript: Path, *, workspace: Path
    ) -> tuple[tuple[ClaimedChange, ...], tuple[ClaimedCommand, ...], int]:
        return claims_from_invocations(
            _pi_invocations(transcript), workspace=workspace, semantics=_PI_SEMANTICS
        )

    def workspace_hint(self, transcript: Path) -> Path | None:
        """Pi's log shape does not record one canonical session cwd."""
        return None

    def blind_spots(self, transcript: Path) -> dict[str, int]:
        """Tools whose calls this adapter cannot look inside."""
        return _pi_blind_spots(transcript)


def _pi_failed_calls(transcript: Path) -> set[str]:
    """Ids the harness itself marked as failed — an attempt, not a claim."""

    failed: set[str] = set()
    for event in _iter_records(transcript):
        call_id: str | None = None
        is_error = False
        if event.get("type") == "message":
            message = event.get("message")
            if isinstance(message, Mapping) and message.get("role") == "toolResult":
                is_error = bool(message.get("isError"))
                raw = message.get("toolCallId")
                call_id = raw if isinstance(raw, str) else None
        elif event.get("type") == "tool_execution_end":
            is_error = bool(event.get("isError"))
            raw = event.get("toolCallId")
            call_id = raw if isinstance(raw, str) else None
        if call_id and is_error:
            failed.add(call_id)
    return failed


def _pi_invocations(
    transcript: Path,
) -> Iterable[tuple[str, Mapping[str, Any], bool]]:
    """Yield ``(tool, arguments, failed)`` — the whole body of "support Pi"."""

    failed = _pi_failed_calls(transcript)
    for event in _iter_records(transcript):
        # Session-file shape: the call lives in an assistant message.
        if event.get("type") == "message":
            message = event.get("message")
            if not isinstance(message, Mapping) or message.get("role") != "assistant":
                continue
            content = message.get("content")
            if not isinstance(content, list):
                continue
            for block in content:
                if not isinstance(block, Mapping) or block.get("type") != "toolCall":
                    continue
                name = str(block.get("name") or "")
                arguments = block.get("arguments")
                if not name or not isinstance(arguments, Mapping):
                    continue
                yield name, arguments, str(block.get("id") or "") in failed
            continue
        # Stdout-stream shape: tool_execution_start carries the whole call.
        if event.get("type") == "tool_execution_start":
            name = str(event.get("toolName") or "")
            arguments = event.get("args")
            if not name or not isinstance(arguments, Mapping):
                continue
            yield name, arguments, str(event.get("toolCallId") or "") in failed


#: Tools that run other tools *inside* themselves.  A code sandbox is the case
#: that matters: the script can call `tools.edit` / `tools.write`, so the file
#: change is real while the transcript only shows one opaque call.
_PI_NESTED_TOOLS = frozenset({"codemode"})


def _pi_blind_spots(transcript: Path) -> dict[str, int]:
    """Nested-tool calls this adapter cannot look inside, by tool name.

    Reporting the count is the honest move: those paths will land in "changed
    but nobody claimed it", and that must not read as evidence of a lie.
    """

    counts: dict[str, int] = {}
    for name, _arguments, _failed in _pi_invocations(transcript):
        if name not in _PI_NESTED_TOOLS:
            continue
        counts[name] = counts.get(name, 0) + 1
    return counts
