"""Review another agent's work by refusing to take its word for it.

Xenon can verify its own runs because every tool call becomes a receipt in its
own ledger.  Another agent — Claude Code, Codex, anything else — has no such
ledger, and its transcript is written by the party being reviewed.  A tool
result in that log saying a test passed is a claim, not evidence: the agent
could have mis-recorded it, or skipped the run and said it did.

So this module splits the two roles:

* The **transcript** supplies only *claims* — which files this session says it
  changed, which commands it says it ran.  Reading them is safe; they are
  labelled as claims and never counted as evidence.
* The **worktree** supplies *facts* — what is actually different on disk,
  observed by Xenon's own :class:`GitWorktreeProbe`.

A claim that the worktree does not corroborate is reported as exactly that.
That is the whole product: the reviewed agent cannot certify itself.

What this deliberately does *not* do is assert that the work was correct.  A
file being dirty proves an edit reached disk, never that the edit was right.
"""

from __future__ import annotations

import hashlib
import json
import ntpath
import os
import posixpath
import re
import shutil
import subprocess
from dataclasses import dataclass, field, replace
from enum import IntEnum
from functools import cache
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath
from typing import Any, Iterable, Iterator, Mapping, Protocol, Sequence

from xenon.kernel.contracts import PropositionKind

SCHEMA = "xenon.external_audit/v0"

#: Tools whose ``file_path``/``path`` input names a file the agent wrote to.
#: Edit and Write are unambiguous.  ``MultiEdit``/``NotebookEdit`` are the same
#: act spelled differently across Claude Code versions.
_WRITE_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit", "str_replace_editor"})

#: Write-like tools that create the file when it does not exist yet.
_CREATE_TOOLS = frozenset({"Write", "NotebookEdit"})

_EDIT_KEYS = ("file_path", "path", "notebook_path")

# Keep the path arguments explicit so redaction can reformat the same messages.
_WORKSPACE_MISMATCH_NOTE = (
    "日志声明它在 {} 里工作，而这次审计的是 {}。"
    "绝对路径的声明照样核；相对路径只相对于会话自己的目录才有意义，"
    "所以那些一律按「无法核验」处理。"
)
_RELATIVE_MISMATCH_PREFIX = "日志声明的工作区是 {}，不是审计的这一个；"
_ALL_RELATIVE_MISMATCH = _RELATIVE_MISMATCH_PREFIX + "相对路径只相对于会话自己的目录才有意义"
_RELATIVE_MISMATCH = _RELATIVE_MISMATCH_PREFIX + "这条是相对路径，无法对应到磁盘"
_CHANGED_PATH_DETAIL = "工作区确有改动（{}）"


class _ClaimPathScope(IntEnum):
    """Evidence in the original spelling that a claim is workspace-relative."""

    UNKNOWN = 0
    POSSIBLY_POSIX_RELATIVE = 1
    LOCAL_POSIX_CANDIDATE = 2
    WORKSPACE_RELATIVE = 3


@dataclass(frozen=True, slots=True)
class ClaimedChange:
    """One file the transcript says the agent wrote to."""

    path: str
    kind: PropositionKind
    tools: tuple[str, ...]
    calls: int
    #: True when the log named an absolute path.  Then the claim is anchored to
    #: that location no matter which directory the session ran in — a relative
    #: path is only meaningful beside the session's own `cwd`.
    absolute: bool = False
    _path_scope: _ClaimPathScope = field(
        default=_ClaimPathScope.UNKNOWN, repr=False, compare=False, kw_only=True
    )


@dataclass(frozen=True, slots=True)
class ClaimedCommand:
    """One shell command the transcript says the agent ran.

    Only ever a claim: the transcript records what the agent *intended* to run
    and what it says came back.  Nothing here is evidence.
    """

    command: str
    tool: str
    exit_code: int | None = None
    result_is_error: bool = False


@dataclass(frozen=True, slots=True)
class Finding:
    """How one claimed change compares to the worktree."""

    path: str
    verified: bool
    detail: str
    #: False when the claim cannot be checked at all — the path is outside the
    #: audited workspace, or there was no VCS to read.  An uncheckable claim is
    #: not a refuted one; conflating them turns "I cannot tell" into "you lied".
    verifiable: bool = True
    #: True when the session's own commands removed the path later.  A scratch
    #: file written and then cleaned up is not a lie, and reporting it as a
    #: contradiction makes an honest agent look like a liar on every run that
    #: tidies up after itself (observed: 10 of 10 "contradictions" in one real
    #: audit were exactly that).
    removed: bool = False
    _worktree_change_path: str | None = field(
        default=None, repr=False, compare=False, kw_only=True
    )


@dataclass(frozen=True, slots=True)
class _ReportPathLinks:
    claim_findings: tuple[int | None, ...]
    gaps_named_in_commands: tuple[bool, ...]
    claim_reasons: tuple[str, ...] | None = None


@dataclass
class ExternalAudit:
    agent: str
    workspace: str
    session: str = ""
    claimed_changes: tuple[ClaimedChange, ...] = ()
    claimed_commands: tuple[ClaimedCommand, ...] = ()
    #: Tool calls the transcript itself reported as failed and were therefore
    #: dropped from the claims — an attempt, not a claim.  Reported so the
    #: final word can say "and M failed calls were dropped" instead of 0.
    dropped_failed: int = 0
    findings: tuple[Finding, ...] = ()
    dirty_paths: tuple[str, ...] = ()
    head: str = ""
    #: The commit the session started from.  Empty when it could not be told,
    #: in which case the comparison falls back to uncommitted changes only.
    base: str = ""
    #: Paths the agent changed that no claim accounts for.  Not an accusation:
    #: a formatter, a build, or a prior session can dirty a worktree.
    unclaimed_paths: tuple[str, ...] = ()
    #: Unclaimed paths that a shell command in the log names (directly or by
    #: directory).  Not evidence that the command wrote them — evidence that the
    #: session *did* talk about them, so "nobody mentioned this" would be false.
    unclaimed_named_in_commands: tuple[str, ...] = ()
    #: Unclaimed paths no command and no claim mentions anywhere in the log.
    unclaimed_silent: tuple[str, ...] = ()
    #: The workspace the transcript says it ran in, when it says one.  A
    #: transcript from another project compared against this one turns every
    #: claim into a contradiction, which is the same false accusation as a
    #: mis-detected format — one level up.
    declared_workspace: str = ""
    notes: list[str] = field(default_factory=list)
    _path_links: _ReportPathLinks | None = field(default=None, repr=False, compare=False)
    _worktree_paths_are_relative: bool = field(default=False, repr=False, compare=False)

    @property
    def verified_paths(self) -> tuple[str, ...]:
        return tuple(item.path for item in self.findings if item.verified)

    @property
    def contradicted_paths(self) -> tuple[str, ...]:
        """Claims the workspace actively refutes: it could be checked, and it
        shows no such change."""

        return tuple(
            item.path for item in self.findings if not item.verified and item.verifiable
        )

    @property
    def unverifiable_paths(self) -> tuple[str, ...]:
        """Claims that could not be checked at all (outside workspace / no VCS)."""

        return tuple(item.path for item in self.findings if not item.verifiable)

    @property
    def evidence_status(self) -> str:
        if not self.claimed_changes:
            return "unverified"
        if self.contradicted_paths:
            return "contradicted"
        if self.unverifiable_paths:
            return "partial" if self.verified_paths else "unverified"
        if self.unclaimed_paths:
            return "partial"
        return "verified"


def _normalized(path: str) -> str:
    return path.replace("\\", "/").strip().lower().lstrip("./").rstrip("/")


_WIN_ABSOLUTE = re.compile(r"^[A-Za-z]:[/\\]")


def _is_absolute(path: str) -> bool:
    """Whether the log anchored this path to a location, on this OS or another.

    A Windows log audited on Linux carries ``C:\\repo\\x.py``; ``Path`` there does
    not call that absolute, but it is: the claim points at a place, not at
    wherever the session happened to be standing.
    """

    text = (path or "").strip()
    if not text:
        return False
    if Path(text).is_absolute():
        return True
    return bool(_WIN_ABSOLUTE.match(text))


def _relative_to(path: str, workspace: Path) -> str:
    """Map an absolute path from the transcript onto the workspace.

    Returns the workspace-relative POSIX path, or the original path when it is
    outside the workspace — which is itself worth reporting rather than hiding:
    a change the probe cannot see is a change Xenon cannot vouch for.
    """

    candidate = Path(path)
    try:
        if candidate.is_absolute():
            return candidate.resolve().relative_to(workspace).as_posix()
    except (ValueError, OSError):
        return path
    return path.replace("\\", "/")


#: Commands that delete paths, on both shells.  Only the *targets* matter here;
#: flags are dropped and globs are kept literally (a glob never equals a claimed
#: path, so it silently does nothing — the safe direction).
_DELETE_RE = re.compile(
    r"(?:^|[;&|(\s])(?:rm|del|erase|remove-item|ri)\b(?P<args>[^;&|)\n]*)", re.I
)


def _removed_paths(commands: Sequence["ClaimedCommand"], workspace: Path) -> set[str]:
    """Normalised paths this session's commands asked to delete."""

    out: set[str] = set()
    for item in commands:
        for match in _DELETE_RE.finditer(item.command or ""):
            for token in match.group("args").split():
                token = token.strip("'\"")
                if not token or token.startswith("-") or token.startswith("/"):
                    continue
                if "*" in token or "?" in token:
                    continue
                out.add(_normalized(_relative_to(token, workspace)))
    return out


def _claim_inside(path: str, workspace: Path) -> bool:
    """Whether the probe could have seen this path at all.

    Adapters map absolute in-workspace paths to relative ones; anything still
    absolute is outside the audited tree, so a missing diff there proves
    nothing about the claim.
    """

    candidate = Path(path)
    # ``../x`` is a claim about a tree we were not given: it is neither
    # confirmed nor contradicted here, so it must not reach the diff check.
    # Checked on the raw string because ``_normalized`` strips leading dots.
    relative = path.replace("\\", "/").strip()
    if relative == ".." or relative.startswith("../"):
        return False
    if not candidate.is_absolute():
        return True
    try:
        candidate.resolve().relative_to(workspace)
        return True
    except (ValueError, OSError):
        return False


#: zstd frame magic.  DeepSeek Harness stores sessions as ``.jsonl.zstd``.
_ZSTD_MAGIC = bytes.fromhex("28b52ffd")


class TranscriptUnreadable(RuntimeError):
    """The transcript exists but this machine cannot decode it."""


def _zstd_decode(raw: bytes, path: Path) -> bytes:
    """Decompress a zstd frame with whatever this interpreter has.

    Three sources, in order of preference: the 3.14 stdlib
    (``compression.zstd``), the ``zstandard`` package, then the ``zstd``
    executable.  The message on failure names the fix, because "no claims" from
    a compressed log would read as "the agent did nothing".
    """

    try:
        from compression.zstd import decompress  # type: ignore[import-not-found]

        return decompress(raw)
    except ImportError:
        pass
    try:
        import zstandard  # type: ignore[import-not-found]

        return zstandard.ZstdDecompressor().decompressobj().decompress(raw)
    except ImportError:
        pass
    binary = shutil.which("zstd")
    if binary:
        done = subprocess.run(  # noqa: S603 - fixed argv, no shell
            [binary, "-d", "-c"], input=raw, capture_output=True, check=False
        )
        if done.returncode == 0:
            return done.stdout
    raise TranscriptUnreadable(_no_decoder_message(path))


def _no_decoder_message(path: Path) -> str:
    return (
        f"{path.name} is zstd-compressed and nothing here can decode it: "
        "install `zstandard` (`pip install zstandard`), or export the session "
        "from the app as plain JSONL and audit that."
    )


def _iter_transcript_lines(path: Path) -> Iterator[str]:
    """Yield the transcript's lines, transparently decompressing zstd.

    Adapters read records, not bytes, so compression is one thing this module
    owns instead of one thing every adapter re-implements.
    """

    try:
        with path.open("rb") as handle:
            head = handle.read(4)
            if head != _ZSTD_MAGIC:
                handle.seek(0)
                for line in handle.read().decode("utf-8", "replace").splitlines():
                    yield line
                return
            raw = head + handle.read()
    except OSError:
        return
    body = _zstd_decode(raw, path)
    for line in body.decode("utf-8", "replace").splitlines():
        yield line


def _iter_records(path: Path) -> Iterator[Mapping[str, Any]]:
    """Yield JSON objects from a JSONL transcript, skipping what will not parse."""

    for line in _iter_transcript_lines(path):
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except ValueError:
            # A truncated final line is normal for a session still running.
            continue
        if isinstance(record, Mapping):
            yield record


def _recorded_cwd(record: Mapping[str, Any]) -> str | None:
    if "cwd" not in record:
        return None
    cwd = record["cwd"]
    return cwd.strip() if isinstance(cwd, str) else ""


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


@dataclass(frozen=True, slots=True)
class ToolSemantics:
    """Which tool names write, and which argument holds the path or command.

    Adding an agent whose transcript is plain tool calls is a *table*, not
    code: give it these four facts and ``claims_from_invocations`` does the
    rest.  Agents with exotic records (patches, shell actions) read their own
    records and call :class:`ClaimBuilder` directly.
    """

    write_tools: frozenset[str] = frozenset()
    create_tools: frozenset[str] = frozenset()
    path_keys: tuple[str, ...] = ("file_path", "path", "notebook_path")
    command_tools: Mapping[str, str] = field(default_factory=dict)


class ClaimBuilder:
    """Accumulate claims from tool calls, one file or command at a time.

    The three things every adapter would otherwise re-implement live here: path
    normalisation, "one edit outranks any number of creates", and dropping a
    call the transcript itself reports as failed.  A failed call is an
    *attempt*, not a claim — counting it would manufacture a contradiction out
    of an error the agent already knew about.
    """

    def __init__(self, workspace: Path) -> None:
        self._workspace = workspace.resolve()
        self._changes: dict[str, dict[str, Any]] = {}
        self._commands: list[ClaimedCommand] = []
        self._cwd_scopes: dict[str, _ClaimPathScope] = {}
        self.dropped_failed = 0

    def change(
        self,
        path: str,
        *,
        created: bool,
        tool: str,
        failed: bool = False,
        cwd: str | None = None,
    ) -> None:
        if failed:
            self.dropped_failed += 1
            return
        raw = (path or "").strip()
        if not raw:
            return
        relative = _relative_to(raw, self._workspace)
        anchored = _is_absolute(raw)
        if relative != raw and Path(raw).is_absolute():
            scope = _ClaimPathScope.WORKSPACE_RELATIVE
        elif not raw.startswith("/") and "\\" not in raw:
            scope = self._scope_for_cwd(cwd)
        else:
            scope = _ClaimPathScope.UNKNOWN
        entry = self._changes.get(_normalized(relative))
        if entry is None:
            entry = {
                "path": relative,
                "path_scope": scope,
                "absolute": anchored,
                "kind": (
                    PropositionKind.FILE_CREATED
                    if created
                    else PropositionKind.FILE_CHANGED
                ),
                "tools": set(),
                "calls": 0,
            }
            self._changes[_normalized(relative)] = entry
        entry["tools"].add(tool)
        entry["calls"] += 1
        entry["absolute"] = entry.get("absolute", False) or anchored
        # A weaker source can share the normalized key with a mapped path.
        entry["path_scope"] = min(entry["path_scope"], scope)
        if not created:
            entry["kind"] = PropositionKind.FILE_CHANGED

    def _scope_for_cwd(self, cwd: str | None) -> _ClaimPathScope:
        if cwd is None:
            return _ClaimPathScope.POSSIBLY_POSIX_RELATIVE
        if cwd not in self._cwd_scopes:
            self._cwd_scopes[cwd] = (
                _ClaimPathScope.LOCAL_POSIX_CANDIDATE
                if _is_posix_cwd(cwd) and _same_dir(cwd, self._workspace)
                else _ClaimPathScope.UNKNOWN
            )
        return self._cwd_scopes[cwd]

    def command(self, command: str, *, tool: str, failed: bool = False) -> None:
        if failed:
            self.dropped_failed += 1
            return
        text = (command or "").strip()
        if text:
            self._commands.append(ClaimedCommand(command=text, tool=tool))

    def result(
        self,
    ) -> tuple[tuple[ClaimedChange, ...], tuple[ClaimedCommand, ...], int]:
        """(claimed changes, claimed commands, dropped-failed-call count).

        The count is the calls the transcript itself reported as failed — an
        attempt, not a claim.  It rides the return so the report can say "and
        M failed calls were dropped" instead of silently undercounting.
        """
        ordered = [
            ClaimedChange(
                path=entry["path"],
                kind=entry["kind"],
                tools=tuple(sorted(entry["tools"])),
                calls=entry["calls"],
                absolute=entry.get("absolute", False),
                _path_scope=entry["path_scope"],
            )
            for entry in sorted(
                self._changes.values(), key=lambda item: _normalized(item["path"])
            )
        ]
        return tuple(ordered), tuple(self._commands), self.dropped_failed


def claims_from_invocations(
    invocations: Iterable[tuple[str, Mapping[str, Any], bool]],
    *,
    workspace: Path,
    semantics: ToolSemantics,
    cwd: str | None = None,
) -> tuple[tuple[ClaimedChange, ...], tuple[ClaimedCommand, ...], int]:
    """Turn ``(tool, arguments, failed)`` triples into claims.

    This is the whole body of "support agent X": a format reader upstream that
    yields triples, and a semantics table that says what its tool names mean.
    """

    builder = ClaimBuilder(workspace)
    for tool, arguments, failed in invocations:
        if tool in semantics.write_tools:
            raw = next(
                (arguments.get(key) for key in semantics.path_keys if arguments.get(key)),
                None,
            )
            if isinstance(raw, str):
                builder.change(
                    raw,
                    created=tool in semantics.create_tools,
                    tool=tool,
                    failed=failed,
                    cwd=cwd,
                )
            continue
        key = semantics.command_tools.get(tool)
        if key:
            command = arguments.get(key)
            if isinstance(command, str):
                builder.command(command, tool=tool, failed=failed)
    return builder.result()


def read_claude_code_claims(
    transcript: Path, *, workspace: Path
) -> tuple[tuple[ClaimedChange, ...], tuple[ClaimedCommand, ...], int]:
    """Extract what the session *claims* it did.  Claims only, never facts."""

    failed_ids = {
        call_id
        for result, _ in _claude_tool_blocks(transcript, "user", "tool_result")
        if result.get("is_error") is True
        and isinstance(call_id := result.get("tool_use_id"), str)
        and call_id.strip()
    }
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
                builder.command(command, tool=name)
    return builder.result()


class ClaimAdapter(Protocol):
    """Turns one transcript format into claims.

    Keyed by *format*, not by vendor: the same agent changes its log shape
    across versions, and two agents can share one.  An adapter may only say
    what the transcript claims — never what actually happened.
    """

    name: str

    def sniff(self, transcript: Path) -> bool:
        """Is this transcript in the format this adapter reads?"""

    def read(
        self, transcript: Path, *, workspace: Path
    ) -> tuple[tuple[ClaimedChange, ...], tuple[ClaimedCommand, ...], int]:
        """(claimed changes, claimed commands, dropped-failed count) — claims only."""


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
                    if len(parts) >= 3:
                        root = "/workspace/" + parts[2]
                        counts[root] = counts.get(root, 0) + 1
    if not counts:
        return ""
    return max(counts, key=lambda item: counts[item])


def _openhands_rootless(text: str, root: str) -> str:
    """Strip the sandbox root from a path, leaving a repo-relative POSIX path."""

    if not root:
        return text
    return text.replace(root + "/", "").replace(root, "")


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
    builder = ClaimBuilder(workspace)
    for name, arguments, is_failed in _openhands_invocations(records, failed):
        if name == "str_replace_editor":
            command = str(arguments.get("command") or "")
            raw = arguments.get("path")
            if command in _OPENHANDS_EDITOR_WRITE and isinstance(raw, str):
                builder.change(
                    _openhands_rootless(raw, root),
                    created=command in _OPENHANDS_EDITOR_CREATE,
                    tool="str_replace_editor",
                    failed=is_failed,
                )
            continue
        if name == "execute_bash":
            command = arguments.get("command")
            if isinstance(command, str):
                builder.command(
                    _openhands_rootless(command, root),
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


#: Every transcript format Xenon can read claims from, in sniffing order.
ADAPTERS: tuple[ClaimAdapter, ...] = (
    ClaudeCodeAdapter(),
    CodexAdapter(),
    DeepSeekHarnessAdapter(),
    PiAdapter(),
    OpenHandsAdapter(),
)


def resolve_adapter(transcript: Path, agent: str = "") -> ClaimAdapter | None:
    """Pick an adapter by explicit name first, then by format.

    An explicit name that matches nothing returns ``None`` rather than falling
    back to sniffing: the caller asked for a specific parser, and quietly using
    another one would attribute claims to the wrong agent.
    """

    if agent:
        for adapter in ADAPTERS:
            if adapter.name == agent:
                return adapter
        return None
    for adapter in ADAPTERS:
        try:
            if adapter.sniff(transcript):
                return adapter
        except OSError:
            continue
    return None


def _first_timestamp(transcript: Path) -> float | None:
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
            stamp = event.get("timestamp")
            if not isinstance(stamp, str):
                continue
            try:
                from datetime import datetime

                return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
            except ValueError:
                continue
    return None


def _baseline_for(transcript: Path, probe: Any) -> str:
    return _baseline_for_started(_first_timestamp(transcript), probe)


def _baseline_for_started(started: float | None, probe: Any) -> str:
    """The commit the session started from, or "" when it cannot be told.

    Guessing wrong here is not cosmetic: a base newer than the session hides
    the session's own work, a base older credits it with someone else's.  So
    the lookup is exact — the newest commit at or before the first event — and
    an unreadable history leaves the base empty rather than inventing one.
    """

    if started is None:
        return ""
    lookup = getattr(probe, "commit_before", None)
    if lookup is None:
        return ""
    return str(lookup(started) or "")


def _head_of(probe: Any) -> str:
    reader = getattr(probe, "head", None)
    if callable(reader):
        return str(reader() or "")
    return ""


def audit(
    transcript: Path,
    *,
    workspace: Path,
    probe: Any | None = None,
    base: str | None = None,
    agent: str = "",
    confirm_path_scope: bool = False,
) -> ExternalAudit:
    """Compare what the transcript claims against what the worktree shows.

    ``base`` is the commit the session started from.  Reviewing a finished
    session against bare ``git status`` asks the wrong question: an agent that
    committed its work leaves a clean worktree, so every committed file would
    look like an unmet claim.  Without an explicit base the earliest commit
    timestamp is used.

    ``probe`` is any object with the :class:`GitWorktreeProbe` shape.  It is
    injected so the kernel-side code stays VCS-agnostic and tests need no git.

    ``confirm_path_scope`` gathers repository name evidence for ambiguous
    paths before producing a redacted display copy.

    ``agent`` names an adapter explicitly; otherwise the transcript format
    decides.  A log in a format no adapter recognises yields no claims at all
    and says so in ``notes`` — guessing would attribute invented claims to the
    reviewed agent, which is exactly the failure this module exists to prevent.
    """

    workspace = workspace.resolve()
    adapter = resolve_adapter(transcript, agent)
    claims: tuple[ClaimedChange, ...] = ()
    commands: tuple[ClaimedCommand, ...] = ()
    dropped_failed = 0
    blind: dict[str, int] = {}
    declared = ""
    if adapter is not None:
        claims, commands, dropped_failed = adapter.read(transcript, workspace=workspace)
        declared = _declared_workspace(transcript)
        spots = getattr(adapter, "blind_spots", None)
        if callable(spots):
            blind = dict(spots(transcript))
    result = compare_claims(
        claims,
        workspace=workspace,
        commands=commands,
        dropped_failed=dropped_failed,
        probe=probe,
        base=base,
        agent=adapter.name if adapter is not None else (agent or "unknown"),
        session=transcript.stem,
        started=_first_timestamp(transcript),
        unrecognised=adapter is None,
        blind_calls=sum(blind.values()),
        declared_workspace=declared,
        confirm_path_scope=confirm_path_scope,
    )
    if adapter is None:
        result.notes.append(
            "无法识别这份对话记录的格式（没有匹配的适配器），未解析任何声称；"
            "如确知来源，可用 --agent 指定解析器。"
        )
    elif blind:
        shown = "、".join(f"{name} ×{count}" for name, count in sorted(blind.items()))
        result.notes.append(
            f"这份日志里有 {shown} 次「把工具藏在脚本里」的调用：其中的写入与删除本适配器看不见。"
            "找不到落地的声明因此按「无法核验」处理，不按冲突处理——看不清不是撒谎。"
        )
    if dropped_failed:
        result.notes.append(
            f"另有 {dropped_failed} 条调用被日志自身标记为失败，已从声明中丢弃——"
            "失败是尝试，不是声明。"
        )
    return result


_DECLARED_CWD_KEYS = ("cwd", "workspace", "workspace_root")


def _declared_workspace(transcript: Path) -> str:
    """The directory the transcript says it ran in, if it says one.

    Every supported format records it: Pi and DeepSeek Harness in the session
    header, Claude Code on each record, Codex in ``session_meta.payload``.  It
    is read defensively — a missing or non-string value is simply "not stated".

    Placeholders are skipped: Codex fixtures sanitise the path to
    ``<WORKSPACE>``, and treating that as a real directory would flag every
    fixture as a mismatch.
    """

    try:
        with transcript.open("r", encoding="utf-8", errors="replace") as stream:
            for index, line in enumerate(stream):
                if index >= 50:
                    break
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                for candidate in _declared_cwd_candidates(record):
                    if isinstance(candidate, str) and candidate.strip():
                        text = candidate.strip()
                        if "<" not in text and text not in (".", "/", "\\"):
                            return text
    except OSError:
        return ""
    return ""


def _declared_cwd_candidates(record: Any) -> tuple[Any, ...]:
    if not isinstance(record, Mapping):
        return ()
    out: list[Any] = []
    for key in _DECLARED_CWD_KEYS:
        if key in record:
            out.append(record[key])
    payload = record.get("payload")
    if isinstance(payload, Mapping):
        for key in _DECLARED_CWD_KEYS:
            if key in payload:
                out.append(payload[key])
    return tuple(out)


def _same_dir(declared: str, workspace: Path) -> bool:
    """Compare two directories the way this OS does (case, separators, links)."""

    try:
        left_text = os.path.realpath(os.path.expanduser(declared))
        left = os.path.normcase(os.path.abspath(left_text))
        right = os.path.normcase(os.path.realpath(str(workspace)))
    except (OSError, ValueError):
        return False
    return left == right


def _is_posix_cwd(cwd: str) -> bool:
    return os.name == "posix" and PurePosixPath(cwd).anchor == "/"


def _confirm_relative_claim_paths(
    claims: tuple[ClaimedChange, ...], probe: Any, *, base: str
) -> tuple[ClaimedChange, ...]:
    candidates = {
        claim.path
        for claim in claims
        if claim._path_scope == _ClaimPathScope.LOCAL_POSIX_CANDIDATE
        and _WIN_ABSOLUTE.match(claim.path)
    }
    read_known_paths = getattr(probe, "known_paths", None)
    if not candidates or not callable(read_known_paths):
        return claims
    confirmed = read_known_paths(candidates, base=base)
    return tuple(
        replace(claim, _path_scope=_ClaimPathScope.WORKSPACE_RELATIVE)
        if claim._path_scope == _ClaimPathScope.LOCAL_POSIX_CANDIDATE and claim.path in confirmed
        else claim
        for claim in claims
    )


def compare_claims(
    claims: Sequence[ClaimedChange],
    *,
    workspace: Path,
    commands: Sequence[ClaimedCommand] = (),
    probe: Any | None = None,
    base: str | None = None,
    agent: str = "unknown",
    session: str = "",
    started: float | None = None,
    unrecognised: bool = False,
    blind_calls: int = 0,
    dropped_failed: int = 0,
    declared_workspace: str = "",
    confirm_path_scope: bool = False,
) -> ExternalAudit:
    """Compare claims against the worktree — the one implementation of it.

    ``audit`` reads a transcript and calls this; ``xenon_verify`` (MCP) takes
    claims from the caller and calls the same thing.  Two entry points, one
    judgement: a second copy of this logic is how "out_of_scope" quietly turns
    into "contradicted" in one path and not the other.
    """

    workspace = workspace.resolve()
    # Use the transcript's own directory to interpret ambiguous POSIX names.
    mismatch = bool(declared_workspace) and not _same_dir(declared_workspace, workspace)
    if not mismatch and _is_posix_cwd(declared_workspace):
        claims = tuple(
            replace(claim, _path_scope=_ClaimPathScope.LOCAL_POSIX_CANDIDATE)
            if claim._path_scope == _ClaimPathScope.POSSIBLY_POSIX_RELATIVE
            else claim
            for claim in claims
        )
    result = ExternalAudit(
        agent=agent,
        workspace=str(workspace),
        session=session,
        claimed_changes=tuple(claims),
        claimed_commands=tuple(commands),
        dropped_failed=dropped_failed,
    )
    # The transcript names the directory it ran in.  When that is not the
    # directory we are about to probe, a *relative* claim in it points at
    # another tree — but an absolute one still points where it says.
    if mismatch:
        result.declared_workspace = declared_workspace
        result.notes.append(
            _WORKSPACE_MISMATCH_NOTE.format(declared_workspace, workspace)
        )

    if probe is None:
        from xenon.catalog.worktree import GitWorktreeProbe

        probe = GitWorktreeProbe(workspace)

    resolved_base = base or _baseline_for_started(started, probe)
    if resolved_base:
        result.base = resolved_base
        changed = probe.changed_since(resolved_base)
    else:
        changed = probe.probe()
        result.notes.append(
            "没有基线：只比较了未提交改动。若这些改动已经提交，这份结论会漏掉它们——"
            "传入起始 commit 再核一次。"
        )
    if confirm_path_scope:
        result.claimed_changes = _confirm_relative_claim_paths(
            result.claimed_changes, probe, base=result.base
        )
    # Did the comparison cover everything the caller might have done, or only
    # what is still uncommitted?  "Not in the set I looked at" is a weaker
    # statement than "the workspace says otherwise", and the wording of a
    # finding has to say which one it is.
    uncommitted_only = not resolved_base
    if changed is None:
        # No VCS, or git refused.  Every claim stays unproven — and saying so
        # is the honest answer, not a reason to fall back to trusting the log.
        result.notes.append(
            "无法读取工作区状态（没有 VCS 或 git 不可用），所有声明均未被核实。"
        )
        result.findings = tuple(
            Finding(
                path=item.path,
                verified=False,
                detail="工作区无法观测，未能核验",
                verifiable=False,
            )
            for item in claims
        )
        return result

    changed = tuple(getattr(changed, "dirty_paths", changed))
    dirty = {_normalized(path): path for path in changed}
    result.dirty_paths = tuple(changed)
    # Git status and diff report paths within the repository.
    result._worktree_paths_are_relative = True
    result.head = _head_of(probe)
    if unrecognised:
        # The worktree facts are real, but nothing can be compared against
        # them: no claim was parsed.  Listing every dirty path as "unclaimed"
        # would read as an accusation against a log we could not read at all.
        return result

    if mismatch and not any(item.absolute for item in claims):
        # Every claim is relative, so all of them are relative to *that* cwd and
        # there is nothing here to probe.  A claim of `README.md` against an
        # unrelated repository "matches" by coincidence, and a coincidence is no
        # more evidence than an absence is proof.
        result.findings = tuple(
            Finding(
                path=item.path,
                verified=False,
                detail=_ALL_RELATIVE_MISMATCH.format(declared_workspace),
                verifiable=False,
            )
            for item in claims
        )
        return result

    removed = _removed_paths(commands, workspace)
    findings: list[Finding] = []
    claimed_normalized: set[str] = set()
    for claim in claims:
        key = _normalized(claim.path)
        claimed_normalized.add(key)
        if not _claim_inside(claim.path, workspace):
            findings.append(
                Finding(
                    path=claim.path,
                    verified=False,
                    detail="不在审计工作区内，无法核验",
                    verifiable=False,
                )
            )
            continue
        if key in dirty:
            findings.append(
                Finding(
                    path=claim.path,
                    verified=True,
                    detail=_CHANGED_PATH_DETAIL.format(dirty[key]),
                    _worktree_change_path=dirty[key],
                )
            )
        elif mismatch and not claim.absolute:
            findings.append(
                Finding(
                    path=claim.path,
                    verified=False,
                    detail=_RELATIVE_MISMATCH.format(declared_workspace),
                    verifiable=False,
                )
            )
        elif blind_calls:
            # The transcript contains calls this adapter cannot look inside, so
            # "not in the diff" no longer means "did not happen": a write or a
            # delete may be sitting in one of those opaque calls.  An audit that
            # cannot see everything must not accuse — that is the same rule as
            # `unverifiable != contradicted`, one level up.
            findings.append(
                Finding(
                    path=claim.path,
                    verified=False,
                    detail=(
                        f"日志里有 {blind_calls} 次不可见的嵌套调用，这条不在工作区改动里，"
                        "但无法排除是它们写入或删除的"
                    ),
                    verifiable=False,
                )
            )
        elif key in removed:
            # Created and cleaned up later by the same session: nothing to see in
            # the worktree, and nothing dishonest about that.  Counting it as a
            # contradiction made 10 of 10 "contradictions" in one real audit be
            # scratch files the agent had removed on purpose.
            findings.append(
                Finding(
                    path=claim.path,
                    verified=False,
                    detail="声明后又被同一次会话删除（日志里有删除命令）",
                    verifiable=False,
                    removed=True,
                )
            )
        else:
            findings.append(
                Finding(
                    path=claim.path,
                    verified=False,
                    detail=(
                        "不在未提交改动里（可能已经提交）——传 base 再核一次"
                        if uncommitted_only
                        else "日志声称改过，工作区没有对应改动"
                    ),
                )
            )
    result.findings = tuple(findings)
    result.unclaimed_paths = tuple(
        path for key, path in sorted(dirty.items()) if key not in claimed_normalized
    )
    # A shell command can write: `python -m tool --output benchmarks/` creates
    # files no `write` call ever names.  Two real sessions did exactly that, and
    # both looked like "changed but never mentioned" until the commands were
    # read.  Saying which paths the log *did* mention keeps the bucket honest
    # without counting them as verified.
    named, silent = _split_by_command(result.unclaimed_paths, commands)
    result.unclaimed_named_in_commands = named
    result.unclaimed_silent = silent
    return result


def _split_by_command(
    paths: Sequence[str], commands: Sequence[ClaimedCommand]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Which unclaimed paths the log's commands actually name.

    Deliberately literal: the command text has to contain the path, or the
    directory that holds it.  A fuzzy guess ("this looks like a build command,
    so it probably wrote everything") would put an opinion where a fact belongs.
    """

    def _haystack() -> str:
        joined = chr(10).join(item.command or "" for item in commands)
        return joined.replace(chr(92), "/").lower()

    hay = _haystack()
    named: list[str] = []
    silent: list[str] = []
    for path in paths:
        needle = _normalized(path)
        if not needle:
            silent.append(path)
            continue
        # `benchmarks/negative/x/main.py` is named by a command that mentions
        # `benchmarks/negative/manifest.yaml`: an ancestor directory is the
        # evidence.  Only ancestors of two or more segments count — `docs/`
        # alone appears in commands that never touch a given file under it.
        parts = needle.split("/")[:-1]
        prefixes = ["/".join(parts[:depth]) for depth in range(len(parts), 0, -1)]
        if needle in hay or any(len(p.split("/")) >= 2 and p + "/" in hay for p in prefixes):
            named.append(path)
        else:
            silent.append(path)
    return tuple(named), tuple(silent)


def _report_path_links(result: ExternalAudit) -> _ReportPathLinks:
    if result._path_links is not None:
        return result._path_links
    first_finding: dict[str, int] = {}
    for index, finding in enumerate(result.findings):
        first_finding.setdefault(_normalized(finding.path), index)
    named = set(result.unclaimed_named_in_commands)
    return _ReportPathLinks(
        claim_findings=tuple(
            first_finding.get(_normalized(claim.path)) for claim in result.claimed_changes
        ),
        gaps_named_in_commands=tuple(path in named for path in result.unclaimed_paths),
    )


def redact_paths(
    result: ExternalAudit, *, home: Path, resolved_home: Path | None = None
) -> ExternalAudit:
    """Make a display copy with absolute paths folded or hashed."""
    links = _report_path_links(result)
    if links.claim_reasons is not None:
        return replace(result, notes=list(result.notes))

    home_roots = (str(home),)
    if resolved_home is not None and resolved_home != home:
        home_roots += (str(resolved_home),)

    @cache
    def display(path: str) -> str:
        # The session may have been recorded on an OS different from this one.
        candidate: PurePath
        if PureWindowsPath(path).is_absolute():
            candidate = PureWindowsPath(ntpath.normpath(path))
        else:
            candidate = PurePosixPath(posixpath.normpath(path))
            if not candidate.is_absolute():
                return path
        for home_root in home_roots:
            try:
                relative = candidate.relative_to(home_root)
            except ValueError:
                continue
            return f"~/{relative.as_posix()}" if relative.parts else "~"
        digest = hashlib.sha256(path.encode("utf-8")).hexdigest()[:8]
        return f"‹outside:{digest}›"

    def display_worktree_path(path: str) -> str:
        if result._worktree_paths_are_relative and not Path(path).is_absolute():
            return path
        return display(path)

    claims: list[ClaimedChange] = []
    relative_findings: dict[int, bool] = {}
    for claim, finding_index in zip(result.claimed_changes, links.claim_findings, strict=True):
        relative = claim._path_scope == _ClaimPathScope.WORKSPACE_RELATIVE
        claims.append(replace(claim, path=claim.path if relative else display(claim.path)))
        if finding_index is not None:
            # A finding follows its claim's scope for the same path spelling.
            relative_findings[finding_index] = (
                relative_findings.get(finding_index, True)
                and relative
                and result.findings[finding_index].path == claim.path
            )

    workspace = display(result.workspace)
    declared = display(result.declared_workspace)
    source_note = _WORKSPACE_MISMATCH_NOTE.format(
        result.declared_workspace, result.workspace
    )
    shown_note = _WORKSPACE_MISMATCH_NOTE.format(declared, workspace)
    detail_replacements = {
        template.format(result.declared_workspace): template.format(declared)
        for template in (_ALL_RELATIVE_MISMATCH, _RELATIVE_MISMATCH)
    }
    # Also recognise the original detail in audit results created by callers.
    worktree_change_details = {
        _CHANGED_PATH_DETAIL.format(path): path for path in result.dirty_paths
    }

    def display_detail(finding: Finding, source: str, target: str) -> str:
        observed = finding._worktree_change_path
        if observed is None and finding.verified:
            observed = worktree_change_details.get(finding.detail)
        if observed is not None:
            # Masked targets keep their label in the reason.
            path = display_worktree_path(observed) if source == target else target
            return _CHANGED_PATH_DETAIL.format(path)
        return detail_replacements.get(finding.detail, finding.detail)

    claim_reasons = tuple(
        display_detail(result.findings[index], source.path, claim.path) if index is not None else ""
        for source, claim, index in zip(
            result.claimed_changes, claims, links.claim_findings, strict=True
        )
    )
    findings = []
    for index, finding in enumerate(result.findings):
        path = finding.path if relative_findings.get(index) else display(finding.path)
        findings.append(
            replace(
                finding,
                path=path,
                detail=display_detail(finding, finding.path, path),
                _worktree_change_path=None,
            )
        )

    return replace(
        result,
        workspace=workspace,
        declared_workspace=declared,
        claimed_changes=tuple(claims),
        findings=tuple(findings),
        dirty_paths=tuple(map(display_worktree_path, result.dirty_paths)),
        unclaimed_paths=tuple(map(display_worktree_path, result.unclaimed_paths)),
        unclaimed_named_in_commands=tuple(
            map(display_worktree_path, result.unclaimed_named_in_commands)
        ),
        unclaimed_silent=tuple(map(display_worktree_path, result.unclaimed_silent)),
        notes=[shown_note if note == source_note else note for note in result.notes],
        # Keep decisions linked to the original paths even if two labels collide.
        _path_links=replace(links, claim_reasons=claim_reasons),
    )


def to_report(result: ExternalAudit) -> dict[str, Any]:
    """Shape an audit like ``xenon.report`` so the same renderers can print it."""

    def _status_of(finding: Finding | None) -> str:
        if finding is None:
            return "unresolved"
        if finding.verified:
            return "bound"
        # "I could not check" is not "the workspace says otherwise".
        return "out_of_scope" if not finding.verifiable else "contradicted"

    links = _report_path_links(result)
    reasons = links.claim_reasons or (
        result.findings[index].detail if index is not None else ""
        for index in links.claim_findings
    )
    claims = []
    for index, (item, finding_index, reason) in enumerate(
        zip(result.claimed_changes, links.claim_findings, reasons, strict=True), start=1
    ):
        finding = result.findings[finding_index] if finding_index is not None else None
        claims.append(
            {
                "id": f"claim-{index}",
                "kind": item.kind.value,
                "target": item.path,
                "status": _status_of(finding),
                "reason": reason,
                "fact_ids": [],
            }
        )
    contradictions = [
        {
            "kind": "claim_not_bound",
            "claim": claim,
            "detail": claim["reason"],
        }
        for claim in claims
        if claim["status"] == "contradicted"
    ]
    out_of_scope = [
        {
            "kind": "claim_out_of_scope",
            "claim": claim,
            "detail": claim["reason"],
        }
        for claim in claims
        if claim["status"] == "out_of_scope"
    ]

    return {
        "schema": SCHEMA,
        "task": {
            "id": result.session,
            "objective": "",
            "workspace": result.workspace,
            "model": "",
            "mode": "external",
            "constraints": [],
            "obligations": [],
        },
        "status": {
            "phase": "audited",
            "accepted": True,
            "evidence_status": result.evidence_status,
            "answer_verified": result.evidence_status == "verified",
            "delivered": True,
            "commit": result.head,
        },
        "integrity": {
            "valid": True,
            "reason": "",
            "events": 0,
            "last_seq": 0,
            "last_hash": "",
        },
        "claims": claims,
        "verdicts": [],
        "gaps": [
            {
                "id": f"unclaimed-{index}",
                "stage": "v0",
                "kind": "file_changed",
                "target": path,
                "reason": (
                    "工作区有改动；日志的命令提到过这个路径，可能是命令写的（未核实）"
                    if named
                    else "工作区有改动，但日志没有对应声明"
                ),
                "attempts": 0,
            }
            for index, (path, named) in enumerate(
                zip(result.unclaimed_paths, links.gaps_named_in_commands, strict=True),
                start=1,
            )
        ],
        "delivery": {
            "verified_paths": list(result.verified_paths),
            "unverified_paths": list(result.contradicted_paths),
            "out_of_scope_paths": list(result.unverifiable_paths),
            "receipt_paths": list(result.dirty_paths),
            "hash_mismatches": [],
        },
        "tools": {
            "calls": len(result.claimed_commands),
            "failures": result.dropped_failed,
            "by_tool": {"Bash": len(result.claimed_commands)},
            "tests": [],
        },
        "contradictions": contradictions,
        "out_of_scope": out_of_scope,
        "answer": "",
        "replay": {
            "ledger": result.workspace,
            "command": (
                f"xenon audit-external {result.session}"
                + (f" --base {result.base[:12]}" if result.base else "")
            ),
        },
        "limits": {
            # Machine-readable, because "the comparison was against the wrong
            # directory" is exactly the kind of thing a client must not have to
            # parse out of a Chinese sentence.
            "workspace_mismatch": bool(result.declared_workspace),
            "declared_workspace": result.declared_workspace or None,
            "note": (
                "外部 agent 的日志只提供声明；事实来自 Xenon 自己观测的工作区。"
                "「工作区确有改动」证明改动落到了磁盘，不证明改动是否正确。"
            )
        },
        "notes": list(result.notes),
    }


__all__ = [
    "ClaimedChange",
    "ClaimedCommand",
    "ExternalAudit",
    "Finding",
    "SCHEMA",
    "audit",
    "read_claude_code_claims",
    "redact_paths",
    "render_audit",
    "to_report",
]


_VERDICTS = {
    "verified": "✅ 声明与工作区一致",
    "partial": "⚠️ 部分声明获佐证；其余无法核验，或存在未声明的改动",
    "contradicted": "❌ 声明与工作区冲突",
    "unverified": "⚠️ 没有可核实的声明",
}


def render_audit(result: ExternalAudit, *, comment: bool = False) -> str:
    """Render an external audit in terms that are true for another agent.

    The ledger renderers say "receipts" and "what actually ran", which is right
    for Xenon's own runs and wrong here: nothing in this report is a receipt.
    Every line below distinguishes what the session *said* from what Xenon
    *observed*.
    """

    lines = [
        f"# External Audit — `{result.agent}` · `{result.session[:12]}`",
        "",
        f"**{_VERDICTS.get(result.evidence_status, result.evidence_status)}**",
        "",
        f"**工作区：** `{result.workspace}`"
        + (f" · **基线：** `{result.base[:12]}`" if result.base else " · **基线：** 未确定")
        # A mismatch makes the whole comparison moot, so it goes above the
        # counts: a reader who sees "30 files changed" first will believe it.
        + (
            "\n**⚠️ 日志说的是另一个目录：** `" + result.declared_workspace + "`"
            if result.declared_workspace
            else ""
        ),
        f"**日志声明：** 改动 {len(result.claimed_changes)} 个文件 · "
        f"命令 {len(result.claimed_commands)} 条；声明只是声明，不是证据。",
        f"**工作区实测：** 相对基线变动 {len(result.dirty_paths)} 个文件"
        f" · **HEAD** `{(result.head or 'none')[:12]}`",
        "",
    ]

    if result.notes:
        for note in result.notes:
            lines.append(f"> {note}")
        lines.append("")

    corroborated = [item for item in result.findings if item.verified]
    contradicted = [
        item for item in result.findings if not item.verified and item.verifiable
    ]
    unverifiable = [
        item for item in result.findings if not item.verifiable and not item.removed
    ]

    if corroborated:
        lines.append(f"## 已获工作区佐证（{len(corroborated)}）")
        lines.append("")
        for item in corroborated[:60]:
            lines.append(f"- `{item.path}`")
        if len(corroborated) > 60:
            lines.append(f"- …另 {len(corroborated) - 60} 个")
        lines.append("")

    if contradicted:
        lines.append(f"## 与工作区冲突（{len(contradicted)}）")
        lines.append("")
        lines.append(
            "> 这些路径在工作区可被检查，但相对基线没有对应的改动。"
        )
        lines.append("")
        for item in contradicted:
            lines.append(f"- `{item.path}` — {item.detail}")
        lines.append("")

    removed_here = [item for item in result.findings if item.removed]
    if removed_here:
        lines.append(f"## 声明后自己删除（{len(removed_here)}）")
        lines.append("")
        lines.append(
            "> 日志里有写入，也有删除命令，工作区现在是干净的。"
            "这是「写→删」，不是「没写」；不计入「与工作区冲突」。"
        )
        lines.append("")
        for item in removed_here:
            lines.append(f"- `{item.path}` — {item.detail}")
        lines.append("")

    if unverifiable:
        lines.append(f"## 无法核验（{len(unverifiable)}）")
        lines.append("")
        lines.append(
            "> 这些声明不在审计工作区内（或工作区没有 VCS），"
            "既不能证实也不能证伪；它们不计入「与工作区冲突」。"
        )
        lines.append("")
        for item in unverifiable:
            lines.append(f"- `{item.path}` — {item.detail}")
        lines.append("")

    if result.unclaimed_silent or result.unclaimed_named_in_commands:
        lines.append(
            f"## 有改动但无人声明（{len(result.unclaimed_paths)}）"
        )
        lines.append("")
        lines.append(
            "> 这些路径相对基线有变动，但日志里没有对应的 `write`/`edit`。"
            "命令也能写文件（重定向、脚本、构建），所以下面按「命令文本里出现过这个路径"
            "或它的上级目录」分开列。分组只做字符串包含，不推断意图：一个模块名被提到、"
            "但路径没出现，也会落在第二组。两类都**不是**已核实的改动。"
        )
        lines.append("")
        if result.unclaimed_named_in_commands:
            lines.append(
                f"### 命令里出现过（{len(result.unclaimed_named_in_commands)}）"
                "——可能是命令写入的，仍未核实"
            )
            lines.append("")
            for path in result.unclaimed_named_in_commands[:40]:
                lines.append(f"- `{path}`")
            extra = len(result.unclaimed_named_in_commands) - 40
            if extra > 0:
                lines.append(f"- …另 {extra} 个")
            lines.append("")
        if result.unclaimed_silent:
            lines.append(
                f"### 命令里没有出现（{len(result.unclaimed_silent)}）"
                "——这条路径的文本没出现在任何命令里"
            )
            lines.append("")
            for path in result.unclaimed_silent[:40]:
                lines.append(f"- `{path}`")
            extra = len(result.unclaimed_silent) - 40
            if extra > 0:
                lines.append(f"- …另 {extra} 个")
        if len(result.unclaimed_paths) > 40:
            lines.append(f"- …另 {len(result.unclaimed_paths) - 40} 个")
        lines.append("")

    lines += [
        "## 如何复现",
        "",
        f"- 会话日志：`{result.session}`",
        f"- 命令：`{('xenon audit-external ' + result.session) + ((' --base ' + result.base[:12]) if result.base else '')}`",
        "",
        "> 外部 agent 的日志只提供声明；事实来自 Xenon 自己观测的工作区。"
        "「工作区确有改动」证明改动落到了磁盘，不证明改动是否正确。",
        "",
    ]
    if comment:
        # A PR comment must lead with the verdict, so the repetition is
        # deliberate: the body is long and a reviewer reads the top only.
        return "\n".join(lines[:6] + ["", *(lines[6:])])
    return "\n".join(lines)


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
