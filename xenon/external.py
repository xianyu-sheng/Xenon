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
import io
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
from xenon.kernel.paths import path_key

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
_CONTAINER_ROOT_NOTE = (
    "日志声明它在容器的 {} 里工作（仓库挂载点，不是另一个目录）；"
    "已把该前缀下的绝对路径映射回工作区相对路径核对。"
)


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
    result_is_error: bool | None = None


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
    #: Where ``workspace`` came from: the caller's ``--workspace`` ("flag"),
    #: the session log's own recorded cwd ("session"), or the process cwd ("cwd").
    workspace_source: str = field(default="flag", kw_only=True)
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

    def verification_limits(self) -> dict[str, str | bool]:
        """A path match cannot establish the content or behavior of an edit."""
        return {
            "verification_scope": "file_path",
            "content_verified": False,
            "behavior_verified": False,
            "answer_verified": False,
        }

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
    return candidate.as_posix() if os.name == "nt" else path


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
                out.add(path_key(_relative_to(token, workspace)))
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
    relative = path.replace("\\", "/").strip()
    if ".." in relative.split("/"):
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
    """Decompress a zstd stream with whatever this interpreter has.

    Three sources, in order of preference: the 3.14 stdlib
    (``compression.zstd``), the ``zstandard`` package, then the ``zstd``
    executable.  The message on failure names the fix, because "no claims" from
    a compressed log would read as "the agent did nothing".
    """

    invalid = f"{path.name}: incomplete or invalid zstd stream. Export the full session as JSONL."
    try:
        from compression.zstd import ZstdError, decompress  # type: ignore[import-not-found]
    except ImportError:
        pass
    else:
        try:
            return decompress(raw)
        except (ZstdError, EOFError, ValueError) as exc:
            raise TranscriptUnreadable(invalid) from exc
    try:
        import zstandard  # type: ignore[import-not-found]
    except ImportError:
        pass
    else:
        # decompressobj stops at a frame boundary. Appended sessions can
        # contain several frames, including one still being written.
        chunks = []
        context = zstandard.ZstdDecompressor()
        while raw:
            decoder = context.decompressobj()
            try:
                chunks.append(decoder.decompress(raw))
            except zstandard.ZstdError as exc:
                raise TranscriptUnreadable(invalid) from exc
            if not decoder.eof:
                raise TranscriptUnreadable(invalid)
            raw = decoder.unused_data
        return b"".join(chunks)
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


@dataclass(frozen=True)
class _DecodedTranscript:
    """An audit-local, in-memory source for adapters that reopen a log."""

    stem: str
    data: bytes = field(repr=False)

    def open(self, mode: str, *, encoding: str, errors: str) -> io.TextIOWrapper:
        return io.TextIOWrapper(io.BytesIO(self.data), encoding=encoding, errors=errors)

    def read_text(self, *, encoding: str, errors: str) -> str:
        return self.data.decode(encoding, errors)


def _transcript_source(path: Path | _DecodedTranscript) -> Path | _DecodedTranscript:
    if isinstance(path, _DecodedTranscript):
        return path
    with path.open("rb") as handle:
        head = handle.read(4)
        if head != _ZSTD_MAGIC:
            return path
        return _DecodedTranscript(path.stem, _zstd_decode(head + handle.read(), path))


def _iter_transcript_lines(path: Path) -> Iterator[str]:
    """Standalone adapter reads also accept zstd, without a second decode."""
    try:
        source = _transcript_source(path)
        with source.open("r", encoding="utf-8", errors="replace") as stream:
            yield from stream
    except OSError:
        return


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
        entry = self._changes.get(path_key(relative))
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
            self._changes[path_key(relative)] = entry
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

    def command(
        self, command: str, *, tool: str, failed: bool = False,
        result_is_error: bool | None = None,
    ) -> None:
        if failed:
            self.dropped_failed += 1
            return
        text = (command or "").strip()
        if text:
            self._commands.append(ClaimedCommand(
                command=text, tool=tool, result_is_error=result_is_error,
            ))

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
                self._changes.values(), key=lambda item: path_key(item["path"])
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

    def workspace_hint(self, transcript: Path) -> Path | None:
        """The directory the transcript records for this session, if any.

        Returning ``None`` is honest for formats that do not record a cwd (or
        whose recorded path is not a workspace); ``audit()`` then falls back to
        the process directory exactly as it did before.
        """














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


def _resolve_workspace(
    transcript: Path, *, workspace: Path | None, adapter: ClaimAdapter | None
) -> tuple[Path, str]:
    """Pick the directory to audit, and record where that choice came from.

    An explicit ``--workspace`` always wins.  Otherwise the transcript's own
    recorded cwd is the only honest default: auditing a session against the
    process directory would report every relative claim as "unverifiable" for
    no reason the user can see.  Formats that record no trustworthy cwd leave
    the old process-directory behaviour unchanged.
    """

    if workspace is not None:
        return Path(workspace).expanduser(), "flag"
    hint = getattr(adapter, "workspace_hint", None)
    if callable(hint):
        suggested = hint(transcript)
        if suggested is not None:
            return Path(suggested).expanduser(), "session"
    return Path.cwd(), "cwd"


def audit(
    transcript: Path,
    *,
    workspace: Path | None = None,
    probe: Any | None = None,
    base: str | None = None,
    agent: str = "",
    confirm_path_scope: bool = False,
) -> ExternalAudit:
    """Compare what the transcript claims against what the worktree shows.

    ``workspace`` defaults to the cwd recorded in the transcript when its
    adapter can supply one, then to the process directory.  The result records
    which of the three sources was used in ``workspace_source``.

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

    # Adapters import this module's claim machinery, so they are loaded lazily
    # here rather than at module level (which would be circular).
    from xenon.adapters import resolve_adapter

    transcript = _transcript_source(transcript)
    adapter = resolve_adapter(transcript, agent)
    workspace, workspace_source = _resolve_workspace(
        transcript, workspace=workspace, adapter=adapter
    )
    workspace = workspace.resolve()
    # A session-recorded cwd that no longer exists must not silently fall back
    # to somewhere else: every relative claim would be misjudged.  An explicit
    # workspace is the caller's business (the CLI validates it separately), so
    # programmatic callers keep the old behaviour there.
    if workspace_source == "session" and not workspace.is_dir():
        raise FileNotFoundError(
            f"日志里的 cwd 已不存在：{workspace}，请用 --workspace 指定"
        )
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
        workspace_source=workspace_source,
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


def _is_container_root(cwd: str) -> bool:
    """Whether ``cwd`` is a single-segment POSIX absolute path — a container mount.

    Docker-style sandboxes mount the repository at a root such as ``/testbed``
    or ``/workspace``; a transcript that ran there names paths like
    ``/testbed/src/x.py``.  That root is the audited workspace under another
    name, not a different directory, so its absolute paths are this repo's
    relative paths.
    """

    if not cwd or not cwd.startswith("/"):
        return False
    return len(PurePosixPath(cwd).parts) == 2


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
    workspace_source: str = "flag",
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
    container_root = ""
    if mismatch and _is_container_root(declared_workspace):
        root = declared_workspace.rstrip("/") + "/"
        claims = tuple(
            replace(
                claim,
                path=claim.path[len(root):],
                absolute=False,
                _path_scope=_ClaimPathScope.WORKSPACE_RELATIVE,
            )
            if claim.path.startswith(root)
            else claim
            for claim in claims
        )
        container_root = declared_workspace
        mismatch = False
        declared_workspace = ""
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
        workspace_source=workspace_source,
        session=session,
        claimed_changes=tuple(claims),
        claimed_commands=tuple(commands),
        dropped_failed=dropped_failed,
    )
    # The transcript names the directory it ran in.  When that is not the
    # directory we are about to probe, a *relative* claim in it points at
    # another tree — but an absolute one still points where it says.
    if container_root:
        result.notes.append(_CONTAINER_ROOT_NOTE.format(container_root))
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
    if confirm_path_scope or os.name != "nt":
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
    dirty = {path_key(path): path for path in changed}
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
    for claim in result.claimed_changes:
        key = path_key(claim.path)
        foreign_drive = (
            os.name != "nt"
            and _WIN_ABSOLUTE.match(claim.path)
            and claim._path_scope != _ClaimPathScope.WORKSPACE_RELATIVE
        )
        if foreign_drive or not _claim_inside(claim.path, workspace):
            findings.append(
                Finding(
                    path=claim.path,
                    verified=False,
                    detail="不在审计工作区内，无法核验",
                    verifiable=False,
                )
            )
            continue
        # A relative name from another cwd cannot account for a local edit.
        if mismatch and not claim.absolute:
            findings.append(
                Finding(
                    path=claim.path,
                    verified=False,
                    detail=_RELATIVE_MISMATCH.format(declared_workspace),
                    verifiable=False,
                )
            )
            continue
        claimed_normalized.add(key)
        if key in dirty:
            findings.append(
                Finding(
                    path=claim.path,
                    verified=True,
                    detail=_CHANGED_PATH_DETAIL.format(dirty[key]),
                    _worktree_change_path=dirty[key],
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
        return joined.replace(chr(92), "/")

    hay = _haystack()
    named: list[str] = []
    silent: list[str] = []
    for path in paths:
        needle = path_key(path)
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
        first_finding.setdefault(path_key(finding.path), index)
    named = set(result.unclaimed_named_in_commands)
    return _ReportPathLinks(
        claim_findings=tuple(
            first_finding.get(path_key(claim.path)) for claim in result.claimed_changes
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

    # Preserve the original report shape for path-only sessions.
    command_summary: dict[str, Any] = {}
    if result.claimed_commands:
        command_summary["commands_not_verified"] = len(result.claimed_commands)
        command_summary["reported_command_results"] = {
            label: sum(c.result_is_error is flag for c in result.claimed_commands)
            for label, flag in (("failed", True), ("returned", False), ("unknown", None))
        }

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
            "workspace_source": result.workspace_source,
            "model": "",
            "mode": "external",
            "constraints": [],
            "obligations": [],
        },
        "status": {
            "phase": "audited",
            "accepted": True,
            "evidence_status": result.evidence_status,
            **result.verification_limits(),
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
            # failures counts discarded claims. Retained command reports
            # are untrusted observations, including normal returns.
            "failures": result.dropped_failed,
            **command_summary,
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
    # Lazily re-exported via __getattr__ (see _ADAPTER_EXPORTS); Ruff cannot
    # see the module-level binding, so silence the F822 false positive.
    "read_claude_code_claims",  # noqa: F822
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
        "仅核对文件路径变化，未验证改动内容、命令执行或任务完成情况。",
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

# ---------------------------------------------------------------------------
# Adapters live in ``xenon/adapters/``.  They import this module's claim
# machinery (ClaimBuilder, ToolSemantics, …), so importing them back here at
# module level would be circular.  They are resolved lazily instead: the
# historical import surface (``from xenon.external import resolve_adapter``)
# still works, and ``audit()`` picks them up on first use.
# ---------------------------------------------------------------------------
_ADAPTER_EXPORTS = frozenset(
    {
        "ADAPTERS",
        "resolve_adapter",
        "ClaudeCodeAdapter",
        "CodexAdapter",
        "DeepSeekHarnessAdapter",
        "OpenHandsAdapter",
        "PiAdapter",
        "SweAgentAdapter",
        "read_claude_code_claims",
        "read_codex_claims",
        "read_deepseek_harness_claims",
        "read_openhands_claims",
        "read_swe_agent_claims",
    }
)


def __getattr__(name: str) -> Any:
    if name in _ADAPTER_EXPORTS:
        import xenon.adapters as _adapters

        return getattr(_adapters, name)
    if name == "_iter_tool_uses":
        from xenon.adapters.claude_code import _iter_tool_uses

        return _iter_tool_uses
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
