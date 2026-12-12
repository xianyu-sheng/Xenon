"""Pi's session log (``~/.pi/agent/sessions/**/*.jsonl``) adapter."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable, Mapping

from xenon.external import (
    ClaimedChange,
    ClaimedCommand,
    ToolSemantics,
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





class PiAdapter:

    """Pi's session log (``~/.pi/agent/sessions/**/*.jsonl``).



    Records are ``{"type": "session"}``, then ``{"type": "message", "message":

    {"role": …, "content": […]}}``; tool calls are ``content[].type ==

    "toolCall"`` with ``id`` / ``name`` / ``arguments``, and each result comes

    back in a ``role: "toolResult"`` message carrying ``toolCallId`` and

    ``isError``.  A call the harness itself reported as failed is an attempt,

    not a claim.

    """



    name = "pi"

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

                    # Claude Code / Codex / DSH all put the role on the record

                    # (`type: "assistant"`); Pi puts it under `message`.

                    if event.get("type") != "message":

                        continue

                    message = event.get("message")

                    if isinstance(message, Mapping) and message.get("role"):

                        return True

        except OSError:

            return False

        return False



    def read(

        self, transcript: Path, *, workspace: Path

    ) -> tuple[tuple[ClaimedChange, ...], tuple[ClaimedCommand, ...], int]:

        return claims_from_invocations(

            _pi_invocations(transcript), workspace=workspace, semantics=_PI_SEMANTICS

        )



    def blind_spots(self, transcript: Path) -> dict[str, int]:

        """Tools whose calls this adapter cannot look inside."""



        return _pi_blind_spots(transcript)

def _pi_records(transcript: Path) -> Iterable[Mapping[str, Any]]:

    for event in _iter_records(transcript):

        if event.get("type") == "message":

            message = event.get("message")

            if isinstance(message, Mapping):

                yield message





def _pi_failed_calls(transcript: Path) -> set[str]:

    """Ids the harness itself marked as failed — an attempt, not a claim."""



    failed: set[str] = set()

    for message in _pi_records(transcript):

        if message.get("role") != "toolResult" or not message.get("isError"):

            continue

        call_id = message.get("toolCallId")

        if isinstance(call_id, str):

            failed.add(call_id)

    return failed





def _pi_invocations(

    transcript: Path,

) -> Iterable[tuple[str, Mapping[str, Any], bool]]:

    """Yield ``(tool, arguments, failed)`` — the whole body of "support Pi"."""



    failed = _pi_failed_calls(transcript)

    for message in _pi_records(transcript):

        if message.get("role") != "assistant":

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

            call_id = str(block.get("id") or "")

            yield name, arguments, call_id in failed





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
