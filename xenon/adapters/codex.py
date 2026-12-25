"""Codex CLI's ``rollout-*.jsonl`` session log adapter."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterator, Mapping

from xenon.external import ClaimBuilder, ClaimedChange, ClaimedCommand, _recorded_cwd


def _codex_records(transcript: Path) -> Iterator[tuple[str, Mapping[str, Any]]]:

    """Yield envelope types and payloads for Codex claims, results and context.



    Only ``response_item`` records declare calls. A ``patch_apply_end`` event

    can supply the outcome for a declared call. Skip incomplete final records

    from sessions that are still running.

    """



    with transcript.open("r", encoding="utf-8", errors="replace") as stream:

        for line in stream:

            line = line.strip()

            if not line:

                continue

            try:

                event = json.loads(line)

            except ValueError:

                continue

            if not isinstance(event, Mapping):

                continue

            envelope = event.get("type")

            payload = event.get("payload")

            if (

                envelope in ("response_item", "event_msg", "session_meta", "turn_context")

                and isinstance(payload, Mapping)

            ):

                yield envelope, payload





#: Response-item types Codex writes; presence of any one is a format signal.

_CODEX_RESPONSE_TYPES = frozenset(

    {

        "message",

        "reasoning",

        "function_call",

        "function_call_output",

        "custom_tool_call",

        "custom_tool_call_output",

        "local_shell_call",

        "web_search_call",

    }

)



#: Codex tool names that run a command (the claim is the command string).

_CODEX_COMMAND_TOOLS = frozenset(

    {"shell_command", "shell", "container.exec", "exec_command"}

)



# The Codex text formatter puts the exit code on the first line, before tool output.

_CODEX_NONZERO_EXIT_HEADER = re.compile(r"Exit code:[ \t]*-?0*[1-9][0-9]*[ \t]*(?:\r?\n|$)")

# Some rollouts carry only the patch tool's diagnostic in the output string.  Both

# patterns below are read with ``re.match``, which anchors at the start of the string;

# they must never be switched to ``re.search``, or a success that merely quotes one of

# these lines would be read as a failure.

_CODEX_PATCH_FAILURE = re.compile(

    r"\s*(?:"

    r"apply_patch verification failed:|invalid hunk\b|Error: Failed to read\b"

    # Issue #520: the read-only sandbox refusal is a rejection too.  The phrase is

    # anchored so a success that merely quotes it stays a claim.

    r"|patch rejected:|blocked by read-only sandbox|rejected by user approval settings"

    r"|writes are blocked"

    r")"

)

# A call stopped by the approval gate never runs, so the patch it carried never landed.

# The text is a notice, not a guess: it states the review did not finish in time.

_CODEX_NOT_EXECUTED = re.compile(

    r"\s*The automatic permission approval review did not finish"

)



#: Patch markers, in the order Codex writes them inside one ``apply_patch``.

_PATCH_FILE_RE = re.compile(

    r"^\*\*\* (Update|Add|Delete) File: (.+)$|^\*\*\* Move to: (.+)$",

    re.MULTILINE,

)





def _codex_object(raw: Any) -> Mapping[str, Any]:

    """Arguments and structured tool outputs may be JSON-encoded strings."""

    if isinstance(raw, Mapping):

        return raw

    if isinstance(raw, str) and raw.strip():

        try:

            parsed = json.loads(raw)

        except ValueError:

            return {}

        return parsed if isinstance(parsed, Mapping) else {}

    return {}





def _codex_result_failed(envelope: str, payload: Mapping[str, Any]) -> bool:

    kind = payload.get("type")

    if envelope == "event_msg":

        return kind == "patch_apply_end" and (

            payload.get("success") is False or payload.get("status") in ("failed", "declined")

        )

    if kind not in ("function_call_output", "custom_tool_call_output"):

        return False

    raw = payload.get("output")

    if isinstance(raw, str) and (

        _CODEX_NONZERO_EXIT_HEADER.match(raw)

        or _CODEX_PATCH_FAILURE.match(raw)

        or _CODEX_NOT_EXECUTED.match(raw)

    ):

        return True

    output = _codex_object(raw)

    for scope in (payload, output, output.get("metadata")):

        if isinstance(scope, Mapping):

            code = scope.get("exit_code")

            if (

                scope.get("success") is False

                or scope.get("status") in ("failed", "declined")

                or (type(code) is int and code != 0)

            ):

                return True

    return False





def _is_apply_patch(payload: Mapping[str, Any]) -> bool:

    return str(payload.get("name") or "") in {"apply_patch", "shell_command_apply_patch"}





def _patch_text(payload: Mapping[str, Any]) -> str:

    raw = payload.get("input")

    if isinstance(raw, str) and raw.strip():

        return raw

    arguments = payload.get("arguments")

    if isinstance(arguments, str):

        try:

            parsed = json.loads(arguments)

        except ValueError:

            return arguments

        if isinstance(parsed, Mapping):

            arguments = parsed

    if isinstance(arguments, Mapping):

        for key in ("input", "patch", "content"):

            value = arguments.get(key)

            if isinstance(value, str) and value.strip():

                return value

    return ""





def _patch_paths(text: str) -> list[tuple[str, str]]:

    """``(path, "add"|"update"|"delete")`` in patch order."""



    found: list[tuple[str, str]] = []

    for match in _PATCH_FILE_RE.finditer(text):

        verb = (match.group(1) or "").lower()

        raw = (match.group(2) or match.group(3) or "").strip()

        if not raw:

            continue

        if verb == "add":

            found.append((raw, "add"))

        elif verb == "delete":

            found.append((raw, "delete"))

        else:

            # Update and Move both mean "this file changed".

            found.append((raw, "update"))

    return found





def read_codex_claims(

    transcript: Path, *, workspace: Path

) -> tuple[tuple[ClaimedChange, ...], tuple[ClaimedCommand, ...], int]:

    """Extract what a Codex session *claims*.  Claims only, never facts.



    Two record shapes carry claims in every Codex version seen so far:



    * ``function_call`` with a command tool → the command string it ran;

    * ``custom_tool_call`` named ``apply_patch`` → the file paths inside the

      patch body (``*** Add File:`` / ``*** Update File:`` / ``*** Delete File:``).



    Anything else (messages, reasoning, web search, plan updates) makes no file

    claim and is ignored rather than guessed at.

    """



    failed_ids = {

        call_id

        for envelope, result in _codex_records(transcript)

        if envelope in ("response_item", "event_msg")

        and isinstance(call_id := result.get("call_id"), str)

        and call_id.strip()

        and _codex_result_failed(envelope, result)

    }

    builder = ClaimBuilder(workspace)

    cwd = None

    for envelope, payload in _codex_records(transcript):

        if envelope in ("session_meta", "turn_context"):

            recorded_cwd = _recorded_cwd(payload)

            if recorded_cwd is not None:

                cwd = recorded_cwd

        if envelope != "response_item":

            continue

        kind = str(payload.get("type") or "")

        name = str(payload.get("name") or "")



        if kind in {"custom_tool_call", "function_call"} and _is_apply_patch(payload):

            call_id = payload.get("call_id")

            failed = isinstance(call_id, str) and call_id in failed_ids

            for raw, verb in _patch_paths(_patch_text(payload)):

                builder.change(

                    raw, created=verb == "add", tool="apply_patch", failed=failed, cwd=cwd

                )

            continue



        # ``local_shell_call`` is a command by its record type, whatever it

        # calls itself; a ``function_call`` has to name a command tool.

        shell_record = kind == "local_shell_call" or (

            kind == "function_call" and name in _CODEX_COMMAND_TOOLS

        )

        if not shell_record:

            continue

        arguments = _codex_object(payload.get("arguments"))

        command = arguments.get("command")

        if isinstance(command, str) and command.strip():

            builder.command(command, tool=name or "shell_command")

            continue

        action = payload.get("action")

        if isinstance(action, Mapping):

            # ``local_shell_call`` puts it under ``action.command``.

            inner = action.get("command")

            if isinstance(inner, str) and inner.strip():

                builder.command(inner, tool=name or "local_shell")

    return builder.result()





class CodexAdapter:

    """Codex CLI's ``rollout-*.jsonl`` session log."""



    name = "codex"

    #: A real rollout starts with ``session_meta``; a file that never shows one

    #: (or a known response item) within this many lines is not this format.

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

                    if event.get("type") == "session_meta":

                        return True

                    payload = event.get("payload")

                    if (

                        event.get("type") == "response_item"

                        and isinstance(payload, Mapping)

                        and payload.get("type") in _CODEX_RESPONSE_TYPES

                    ):

                        return True

        except OSError:

            return False

        return False



    def read(

        self, transcript: Path, *, workspace: Path

    ) -> tuple[tuple[ClaimedChange, ...], tuple[ClaimedCommand, ...], int]:

        return read_codex_claims(transcript, workspace=workspace)

    def workspace_hint(self, transcript: Path) -> Path | None:
        """The cwd Codex records in ``session_meta`` (or the first turn context)."""

        try:
            for envelope, payload in _codex_records(transcript):
                if envelope in ("session_meta", "turn_context"):
                    cwd = _recorded_cwd(payload)
                    if cwd and "<" not in cwd and cwd not in (".", "/", "\\"):
                        return Path(cwd)
        except OSError:
            return None
        return None
