"""DeepSeek Harness's ``session.v4.jsonl.zstd`` session log adapter."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable, Mapping

from xenon.external import (
    ClaimedChange,
    ClaimedCommand,
    ToolSemantics,
    TranscriptUnreadable,
    _iter_records,
    _recorded_cwd,
    claims_from_invocations,
)

#: DeepSeek Harness's tool names, from ``request/header`` in real sessions:

#: ``write`` creates, ``edit`` replaces a string in place, ``pwsh``/``bash``

#: run commands.  A new agent whose records are plain tool calls needs exactly

#: this much and no code.

_DEEPSEEK_SEMANTICS = ToolSemantics(

    write_tools=frozenset({"write", "edit"}),

    create_tools=frozenset({"write"}),

    path_keys=("file_path",),

    command_tools={"pwsh": "command", "bash": "command", "shell": "command"},

)



#: Record types that only this format has.  Used for sniffing.

_DEEPSEEK_RECORDS = frozenset(

    {"tool/call", "turn/start", "agent/inbox/spliced", "sandbox/mode"}

)



#: DSH header fields that Pi's header does not have.  ``type == "session"`` used

#: to be enough on its own — and then a Pi session (which also starts with

#: ``{"type": "session", "version": 3, …}``) was read as DSH, parsed into zero

#: claims, and every file the session touched came back as "changed but nobody

#: claimed it".  A false accusation is the one output this module must never

#: produce, so the generic record name is no longer a format signal.

_DEEPSEEK_SESSION_MARKERS = frozenset({"agentPreset", "createdAt"})





def read_deepseek_harness_claims(

    transcript: Path, *, workspace: Path

) -> tuple[tuple[ClaimedChange, ...], tuple[ClaimedCommand, ...], int]:

    """Extract what a DeepSeek Harness session *claims*.  Claims only, never facts.



    Records are paired: ``tool/call`` carries ``callId`` + ``name`` +

    ``arguments`` (a JSON string), ``tool/result`` carries the same ``callId``

    in ``message.toolCallId`` and an ``isError`` flag.  A call that came back

    with ``isError`` is an attempt, not a claim — the agent already knew.

    """



    records = list(_iter_records(transcript))

    cwd = next(

        (_recorded_cwd(record) for record in records if record.get("type") == "session"),

        None,

    )

    failed = _deepseek_failed_calls(records)

    invocations: list[tuple[str, Mapping[str, Any], bool]] = []

    for record in records:

        if record.get("type") != "tool/call":

            continue

        data = record.get("data")

        if not isinstance(data, Mapping):

            continue

        name = str(data.get("name") or "")

        arguments = data.get("arguments")

        if isinstance(arguments, str):

            try:

                arguments = json.loads(arguments)

            except ValueError:

                arguments = {}

        if not isinstance(arguments, Mapping):

            arguments = {}

        invocations.append((name, arguments, str(data.get("callId") or "") in failed))

    return claims_from_invocations(

        invocations, workspace=workspace, semantics=_DEEPSEEK_SEMANTICS, cwd=cwd

    )





def _deepseek_failed_calls(records: Iterable[Mapping[str, Any]]) -> set[str]:

    """IDs of tool calls the session itself reports as errored."""



    failed: set[str] = set()

    for record in records:

        if record.get("type") != "tool/result":

            continue

        data = record.get("data")

        message = data.get("message") if isinstance(data, Mapping) else None

        if not isinstance(message, Mapping) or not message.get("isError"):

            continue

        identifier = str(message.get("toolCallId") or "")

        if identifier:

            failed.add(identifier)

    return failed





class DeepSeekHarnessAdapter:

    """DeepSeek Harness's ``session.v4.jsonl.zstd`` (plain JSONL when exported)."""



    name = "deepseek-harness"

    _SNIFF_LINES = 200



    def sniff(self, transcript: Path) -> bool:

        try:

            for index, record in enumerate(_iter_records(transcript)):

                if index >= self._SNIFF_LINES:

                    break

                kind = record.get("type")

                if kind in _DEEPSEEK_RECORDS:

                    return True

                if kind == "session" and _DEEPSEEK_SESSION_MARKERS & set(record):

                    return True

        except TranscriptUnreadable:

            # Decoding is the caller's problem to report, not a sniff verdict.

            return False

        return False



    def read(

        self, transcript: Path, *, workspace: Path

    ) -> tuple[tuple[ClaimedChange, ...], tuple[ClaimedCommand, ...], int]:

        return read_deepseek_harness_claims(transcript, workspace=workspace)

    def workspace_hint(self, transcript: Path) -> Path | None:
        """The cwd recorded in the session header, when this log has one."""

        try:
            for record in _iter_records(transcript):
                if record.get("type") == "session":
                    cwd = _recorded_cwd(record)
                    if cwd and "<" not in cwd and cwd not in (".", "/", "\\"):
                        return Path(cwd)
        except (OSError, TranscriptUnreadable):
            return None
        return None
