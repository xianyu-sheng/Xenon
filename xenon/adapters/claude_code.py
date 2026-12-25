"""Claude Code's JSONL session log adapter."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping

from xenon.external import (
    _CREATE_TOOLS,
    _EDIT_KEYS,
    _WRITE_TOOLS,
    ClaimBuilder,
    ClaimedChange,
    ClaimedCommand,
    _iter_records,
    _recorded_cwd,
)


def _claude_tool_blocks(

    path: Path, role: str, block_type: str

) -> Iterator[tuple[Mapping[str, Any], str | None]]:

    """Select blocks and their working directories from Claude Code events."""

    for event in _iter_records(path):

        if event.get("type") != role:

            continue

        message = event.get("message")

        content = message.get("content") if isinstance(message, Mapping) else None

        if not isinstance(content, list):

            continue

        cwd = _recorded_cwd(event)

        for block in content:

            if isinstance(block, Mapping) and block.get("type") == block_type:

                yield block, cwd





def _iter_tool_uses(path: Path) -> Iterable[tuple[Mapping[str, Any], str | None]]:

    """Yield assistant tool calls from a Claude Code transcript."""

    return _claude_tool_blocks(path, "assistant", "tool_use")

def read_claude_code_claims(

    transcript: Path, *, workspace: Path

) -> tuple[tuple[ClaimedChange, ...], tuple[ClaimedCommand, ...], int]:

    """Extract what the session *claims* it did.  Claims only, never facts."""



    # Pair by ID, independent of transcript order. A missing, malformed
    # or conflicting result is unknown, never independent execution evidence.
    outcomes: dict[str, bool | None] = {}
    failed_ids: set[str] = set()
    for result, _ in _claude_tool_blocks(transcript, "user", "tool_result"):
        call_id = result.get("tool_use_id")
        if not isinstance(call_id, str) or not call_id.strip():
            continue
        flag = result.get("is_error")
        if flag is True:
            failed_ids.add(call_id)
        if not isinstance(flag, bool) or (call_id in outcomes and outcomes[call_id] is not flag):
            flag = None
        outcomes[call_id] = flag

    builder = ClaimBuilder(workspace)

    for block, cwd in _iter_tool_uses(transcript):

        name = str(block.get("name") or "")

        payload = block.get("input")

        if not isinstance(payload, Mapping):

            continue

        if name in _WRITE_TOOLS:

            raw = next(

                (payload.get(key) for key in _EDIT_KEYS if payload.get(key)), None

            )

            if isinstance(raw, str) and raw.strip():

                call_id = block.get("id")

                builder.change(

                    raw.strip(),

                    created=name in _CREATE_TOOLS,

                    tool=name,

                    failed=isinstance(call_id, str) and call_id in failed_ids,

                    cwd=cwd,

                )

            continue

        if name == "Bash":

            command = payload.get("command")

            if isinstance(command, str):

                call_id = block.get("id")
                builder.command(
                    command, tool=name,
                    result_is_error=outcomes.get(call_id) if isinstance(call_id, str) else None,
                )

    return builder.result()

class ClaudeCodeAdapter:

    """Claude Code's JSONL session log."""



    name = "claude-code"

    #: How far into the file sniffing looks before giving up.  A real session

    #: has assistant/user records within the first handful of lines; a file

    #: that does not is not this format, and reading all of it proves nothing.

    _SNIFF_LINES = 200



    def sniff(self, transcript: Path) -> bool:

        try:

            with transcript.open("r", encoding="utf-8", errors="replace") as stream:

                for index, line in enumerate(stream):

                    if index >= self._SNIFF_LINES:

                        break

                    line = line.strip()

                    if not line:

                        continue

                    try:

                        event = json.loads(line)

                    except ValueError:

                        continue

                    if not isinstance(event, Mapping):

                        continue

                    if event.get("type") not in ("assistant", "user"):

                        continue

                    message = event.get("message")

                    if isinstance(message, Mapping) and isinstance(

                        message.get("content"), list

                    ):

                        return True

        except OSError:

            return False

        return False



    def read(

        self, transcript: Path, *, workspace: Path

    ) -> tuple[tuple[ClaimedChange, ...], tuple[ClaimedCommand, ...], int]:

        return read_claude_code_claims(transcript, workspace=workspace)

    def workspace_hint(self, transcript: Path) -> Path | None:
        """Claude Code records cwd per event, not as one session anchor."""

        return None
