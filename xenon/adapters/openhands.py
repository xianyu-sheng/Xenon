"""OpenHands's event stream (OpenAI chat shape) adapter."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping

from xenon.external import (
    ClaimBuilder,
    ClaimedChange,
    ClaimedCommand,
    TranscriptUnreadable,
    _iter_records,
)

#: OpenHands's editor sub-commands that write a file, and which of them *create*.

#: ``view`` reads and must never be read as a change; ``undo_edit`` reverts and

#: is deliberately left out rather than guessing which direction it goes.

_OPENHANDS_EDITOR_WRITE = frozenset({"str_replace", "insert", "create"})

_OPENHANDS_EDITOR_CREATE = frozenset({"create"})



#: Failure signals in an OpenHands observation.  OpenHands wraps a shell result

#: with an explicit exit code, and a failed editor edit says the target text was

#: not found.  A non-zero exit code is the only shell signal trusted here — a

#: bare "Error"/"not found" inside a *successful* command's stdout is common, so

#: those words alone must not turn a run into an attempt.

_OPENHANDS_FAILURE = re.compile(

    r"exit code (?:[1-9][0-9]*)\b"

    r"|string to replace was not found"

    r"|file to edit was not found",

    re.IGNORECASE,

)





def _openhands_failed_calls(records: Iterable[Mapping[str, Any]]) -> set[str]:

    """Tool-call IDs whose observation reports a failure.



    OpenHands has no ``isError`` flag; the observation text is the signal.

    """



    failed: set[str] = set()

    for record in records:

        if record.get("role") != "tool":

            continue

        identifier = str(record.get("tool_call_id") or "")

        content = record.get("content")

        if identifier and isinstance(content, str) and _OPENHANDS_FAILURE.search(content):

            failed.add(identifier)

    return failed





def _openhands_invocations(

    records: Iterable[Mapping[str, Any]], failed: set[str]

) -> Iterator[tuple[str, Mapping[str, Any], bool]]:

    """Yield ``(tool, arguments, failed)`` from OpenHands assistant records.



    OpenHands logs the OpenAI chat shape: an assistant record's ``tool_calls``

    carry ``function.name`` + ``function.arguments`` (a JSON string), and the

    matching ``tool`` record carries the observation back under the same

    ``tool_call_id``.

    """



    for record in records:

        calls = record.get("tool_calls")

        if not isinstance(calls, list):

            continue

        for call in calls:

            if not isinstance(call, Mapping):

                continue

            function = call.get("function")

            if not isinstance(function, Mapping):

                continue

            name = str(function.get("name") or "")

            arguments = function.get("arguments")

            if isinstance(arguments, str):

                try:

                    arguments = json.loads(arguments)

                except ValueError:

                    arguments = {}

            if not isinstance(arguments, Mapping):

                arguments = {}

            identifier = str(call.get("id") or "")

            yield name, arguments, bool(identifier) and identifier in failed





def _openhands_sandbox_root(records: Iterable[Mapping[str, Any]]) -> str:

    """The container workspace root (``/workspace/<repo>``), or ``""``.



    OpenHands runs in a sandbox whose repository sits at a fixed prefix such as

    ``/workspace/python-pillow__Pillow__6.0``.  The transcript never maps that

    prefix onto the host workspace, so a claim left absolute would point outside

    the audited tree and read as ``out_of_scope`` instead of being checked.  The

    root is the most-common first component under ``/workspace/``, gathered from

    editor paths and ``cd`` commands alike.

    """



    counts: dict[str, int] = {}

    for record in records:

        calls = record.get("tool_calls")

        if not isinstance(calls, list):

            continue

        for call in calls:

            if not isinstance(call, Mapping):

                continue

            function = call.get("function")

            if not isinstance(function, Mapping):

                continue

            name = str(function.get("name") or "")

            arguments = function.get("arguments")

            if isinstance(arguments, str):

                try:

                    arguments = json.loads(arguments)

                except ValueError:

                    arguments = {}

            if not isinstance(arguments, Mapping):

                arguments = {}

            candidates: list[str] = []

            if name == "str_replace_editor":

                raw = arguments.get("path")

                if isinstance(raw, str):

                    candidates.append(raw)

            elif name == "execute_bash":

                command = arguments.get("command")

                if isinstance(command, str):

                    candidates.extend(

                        "/workspace/" + match.group(1)

                        for match in re.finditer(

                            r"(?:^|[;&|(\s])cd\s+/workspace/([^/\s;|]+)", command

                        )

                    )

            for candidate in candidates:

                if candidate.startswith("/workspace/"):

                    parts = candidate.split("/", 3)

                    if len(parts) >= 3 and parts[2] not in ("", ".", ".."):

                        root = "/workspace/" + parts[2]

                        counts[root] = counts.get(root, 0) + 1

    if not counts:

        return ""

    return max(counts, key=lambda item: counts[item])





def _openhands_rootless(text: str, root: str) -> str:
    """Map only a full sandbox directory at the start of a shell word."""
    if not root:
        return text
    boundary = r"""(?<![^\s;&|('"'])""" + re.escape(root)
    text = re.sub(boundary + "/", "", text)
    return re.sub(boundary + r"""(?=$|[\s;&|)'"])""", ".", text)


def read_openhands_claims(

    transcript: Path, *, workspace: Path

) -> tuple[tuple[ClaimedChange, ...], tuple[ClaimedCommand, ...], int]:

    """Extract what an OpenHands session *claims*.  Claims only, never facts.



    ``str_replace_editor`` is one tool with sub-commands, so it is read here

    rather than through a plain semantics table: ``view`` only reads, ``create``

    creates, ``str_replace`` / ``insert`` change a file in place.

    """



    records = list(_iter_records(transcript))

    failed = _openhands_failed_calls(records)

    root = _openhands_sandbox_root(records)
    # A local checkout may itself be /workspace/repo or a nested worktree.
    # Leave its absolute paths to ClaimBuilder, including outside siblings.
    host = workspace.resolve()
    if root and (host.is_relative_to(root) or host == Path("/workspace")):
        root = ""

    builder = ClaimBuilder(workspace)

    for name, arguments, is_failed in _openhands_invocations(records, failed):

        if name == "str_replace_editor":

            command = str(arguments.get("command") or "")

            raw = arguments.get("path")

            if command in _OPENHANDS_EDITOR_WRITE and isinstance(raw, str):

                builder.change(

                    raw.removeprefix(root + "/") if root else raw,

                    created=command in _OPENHANDS_EDITOR_CREATE,

                    tool="str_replace_editor",

                    failed=is_failed,

                )

            continue

        if name == "execute_bash":

            shell_command = arguments.get("command")

            if isinstance(shell_command, str):

                builder.command(

                    _openhands_rootless(shell_command, root),

                    tool="execute_bash",

                    failed=is_failed,

                )

    return builder.result()





class OpenHandsAdapter:

    """OpenHands's event stream (the OpenAI chat shape: ``role`` / ``content`` /

    ``tool_calls`` / ``tool_call_id`` / ``name``)."""



    name = "openhands"

    _SNIFF_LINES = 200



    def sniff(self, transcript: Path) -> bool:

        try:

            for index, record in enumerate(_iter_records(transcript)):

                if index >= self._SNIFF_LINES:

                    break

                if record.get("role") == "assistant" and isinstance(

                    record.get("tool_calls"), list

                ):

                    return True

        except TranscriptUnreadable:

            return False

        return False



    def read(

        self, transcript: Path, *, workspace: Path

    ) -> tuple[tuple[ClaimedChange, ...], tuple[ClaimedCommand, ...], int]:

        return read_openhands_claims(transcript, workspace=workspace)

    def workspace_hint(self, transcript: Path) -> Path | None:
        """OpenHands event streams do not record one canonical cwd."""

        return None
