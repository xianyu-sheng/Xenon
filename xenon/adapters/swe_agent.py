"""SWE-agent's trajectory, in either of its two on-disk shapes.

The reviewed session may be:

* the chat form emitted by ``nebius/SWE-agent-trajectories`` — a JSON array (or
  JSONL) of records ``{"role": "system"|"ai"|"user", "text": ...}`` where the
  model's action sits in a fenced code block inside an ``ai`` record's text;
* SWE-agent's native ``.traj`` — a JSON object ``{"info": ..., "trajectory":
  [{"action": ..., "observation": ...}, ...]}``.

The *action* is SWE-agent's free-text DSL:

* ``open <path> [line]`` — make ``<path>`` the current file (no claim);
* ``create <path>`` — create ``<path>`` (a claim, and the new current file);
* ``edit <start>:<end>`` — change the *current* file (a claim);
* anything else — a shell command (a claim, used for delete detection and naming).

The one thing this format makes hard is exactly what an audit must not get
wrong: ``edit`` never names its file — it edits whatever ``open``/``create``
made current.  So the adapter tracks that state and only records an ``edit``
when it knows the target; an edit with no known current file is counted as a
blind spot, not guessed at.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterator, Mapping

from xenon.external import ClaimBuilder, ClaimedChange, ClaimedCommand

#: Actions that are navigation/surrender, not file claims and not shell commands.
_SWA_NON_CLAIM = frozenset(
    {"scroll_up", "scroll_down", "scroll_right", "scroll_left", "submit", "exit"}
)

#: A fenced code block inside an ``ai`` record is the action; everything else is
#: prose that makes no claim.
_FENCE_RE = re.compile(r"```[^\n]*\n(.*?)```", re.DOTALL)

#: Failure signals in an observation.  SWE-agent has no exit-code wrapper and no
#: ``isError`` flag; the observation text is the only signal.  Only the *first
#: line* is read: a successful ``open``/``edit`` echoes the whole file, whose
#: body can trivially contain "not found" etc., so scanning all of it would turn
#: a success into an attempt.  "syntax error(s)" is deliberately absent: SWE-agent
#: still applies that edit and only reports a linter warning, so the file really
#: did change.
_SWA_FAILED_ACTION = re.compile(
    r"not found|no such file|does not exist|already exists|cannot open"
    r"|could not be applied|out of range|did not apply",
    re.IGNORECASE,
)


def _action_failed(observation: str) -> bool:
    if not observation:
        return False
    return _SWA_FAILED_ACTION.search(observation.splitlines()[0]) is not None


def _load_json(raw: str) -> Any:
    try:
        return json.loads(raw)
    except ValueError:
        return None


def _chat_records(raw: str, data: Any) -> list[tuple[str, str]]:
    """``(role, text)`` pairs from the chat form, whichever way it was written."""

    entries: list[tuple[str, str]] = []

    def add(record: Mapping[str, Any]) -> None:
        role = record.get("role")
        if not isinstance(role, str):
            return
        # The first record is ``role: "system"`` with the prompt under
        # ``system_prompt`` and ``text`` unset.
        text = record.get("text") or record.get("system_prompt") or ""
        if isinstance(text, str):
            entries.append((role, text))

    if isinstance(data, list):
        for item in data:
            if isinstance(item, Mapping):
                add(item)
        return entries
    # Not a single JSON document: treat it as JSONL.
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, Mapping):
            add(item)
    return entries


def _first_fence(text: str) -> str:
    match = _FENCE_RE.search(text or "")
    return match.group(1).strip() if match else ""


def _action_head(action: str) -> str:
    return (action.split(None, 1)[0] if action.strip() else "").lower()


def _open_target(action: str) -> str:
    """The path an ``open`` names, dropping its optional trailing line number."""

    arg = action[len("open") :].strip()
    tokens = arg.rsplit(None, 1)
    if len(tokens) == 2 and tokens[1].isdigit():
        arg = tokens[0]
    return arg.strip("\"' ")


def _create_target(action: str) -> str:
    return action[len("create") :].strip().strip("\"' ")


def _swe_agent_steps(transcript: Path) -> Iterator[tuple[str, str]]:
    """Yield ``(action, observation)`` pairs, normalising the two on-disk shapes."""

    try:
        raw = transcript.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return
    data = _load_json(raw)
    if isinstance(data, Mapping) and isinstance(data.get("trajectory"), list):
        for step in data["trajectory"]:
            if not isinstance(step, Mapping):
                continue
            action = step.get("action")
            observation = step.get("observation")
            if isinstance(action, str) and action.strip():
                yield action, observation if isinstance(observation, str) else ""
        return
    records = _chat_records(raw, data)
    for index, (role, text) in enumerate(records):
        if role != "ai":
            continue
        action = _first_fence(text)
        if not action:
            continue
        observation = ""
        if index + 1 < len(records) and records[index + 1][0] == "user":
            observation = records[index + 1][1]
        yield action, observation


def _swe_agent_events(transcript: Path) -> Iterator[tuple[str, str, bool]]:
    """Yield ``(kind, payload, failed)`` with the current-file state resolved.

    ``kind`` is ``"create"`` (payload = path), ``"edit"`` (payload = current
    file, empty when unknown), or ``"command"`` (payload = the command text).
    """

    current_file = ""
    for action, observation in _swe_agent_steps(transcript):
        head = _action_head(action)
        failed = _action_failed(observation)
        if head == "open":
            # A failed open leaves the current file unchanged: the model named a
            # path the environment could not open, so it must not be credited to
            # a later ``edit``.
            if not failed:
                target = _open_target(action)
                if target:
                    current_file = target
            continue
        if head == "create":
            target = _create_target(action)
            if not target:
                continue
            if not failed:
                current_file = target
            yield "create", target, failed
            continue
        if head == "edit":
            yield "edit", current_file, failed
            continue
        if head in _SWA_NON_CLAIM:
            continue
        yield "command", action, False


def read_swe_agent_claims(
    transcript: Path, *, workspace: Path
) -> tuple[tuple[ClaimedChange, ...], tuple[ClaimedCommand, ...], int]:
    """Extract what a SWE-agent trajectory *claims*.  Claims only, never facts."""

    builder = ClaimBuilder(workspace)
    for kind, payload, failed in _swe_agent_events(transcript):
        if kind == "create":
            builder.change(payload, created=True, tool="create", failed=failed)
        elif kind == "edit":
            if payload:
                builder.change(payload, created=False, tool="edit", failed=failed)
        elif kind == "command":
            builder.command(payload, tool="bash")
    return builder.result()


def _swe_agent_blind_edits(transcript: Path) -> int:
    """``edit`` actions whose target file could not be determined."""

    return sum(
        1 for kind, payload, _failed in _swe_agent_events(transcript)
        if kind == "edit" and not payload
    )


class SweAgentAdapter:
    """SWE-agent's trajectory: the nebius chat form or the native ``.traj``."""

    name = "swe-agent"
    _SNIFF_LINES = 200

    def sniff(self, transcript: Path) -> bool:
        try:
            raw = transcript.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
        data = _load_json(raw)
        if isinstance(data, Mapping) and isinstance(data.get("trajectory"), list):
            return True
        # The chat form is the only one whose records carry ``role: "ai"``:
        # OpenHands uses ``assistant``, Pi nests the role under ``message``, and
        # the Codex/Claude/DSH records are ``type``-keyed.
        for role, _text in _chat_records(raw, data)[: self._SNIFF_LINES]:
            if role == "ai":
                return True
        return False

    def read(
        self, transcript: Path, *, workspace: Path
    ) -> tuple[tuple[ClaimedChange, ...], tuple[ClaimedCommand, ...], int]:
        return read_swe_agent_claims(transcript, workspace=workspace)

    def workspace_hint(self, transcript: Path) -> Path | None:
        """SWE-agent trajectories do not record a single canonical cwd."""
        return None

    def blind_spots(self, transcript: Path) -> dict[str, int]:
        count = _swe_agent_blind_edits(transcript)
        return {"edit_without_open": count} if count else {}
