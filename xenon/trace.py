"""The tee: record what a harness actually executed (#496).

Xenon does not run these calls and never will — the harness keeps its own tools,
its own fidelity, its own loop.  This module is the other half of the seam: an
adapter that sits on the harness's tool boundary (Pi's ``tool_call`` /
``tool_result``) calls ``record`` before and after each call, and the stream is
appended here.

The events are the *same* ``TOOL_STARTED`` / ``TOOL_RECEIPT`` the kernel writes,
so every existing projection — ``replay``, ``evidence``, ``stats`` — reads a
tee'd session and a Xenon-run session identically.  A second schema would be a
second truth.

Three rules, and each exists because its absence makes the record lie:

* **Idempotent by call id.** The adapter may retry after a reconnect; a retry
  must not double-count a call.
* **Start without end is evidence, not garbage.** A crash mid-call is exactly
  what a human wants to see, so the orphan stays in the record.
* **A gap is recorded, not implied.** When the adapter could not reach Xenon it
  keeps going (fail-open) and later says "I missed calls between T1 and T2".
  Without that, "nothing recorded" and "nothing happened" would look the same.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping

from xenon.kernel.contracts import ReceiptStatus, ToolReceipt
from xenon.ledger.events import EventKind, EventSource, receipt_event_payload
from xenon.ledger.store import Ledger, LedgerError

#: Tools whose receipt names one path it claims to have written.  Only these can
#: be held to "you said you wrote P, the workspace disagrees" — a shell command's
#: paths are prose, and prose cannot be verified per path.
STRUCTURED_WRITERS = frozenset(
    {"write", "edit", "apply_patch", "create_file", "multiedit", "str_replace"}
)


def default_ledger_dir() -> Path:
    from xenon.ledger.paths import ledger_root

    return ledger_root()


def trace_path(session: str, directory: Path | str | None = None) -> Path:
    safe = "".join(ch if ch.isalnum() or ch in "-_." else "-" for ch in session) or "session"
    return Path(directory or default_ledger_dir()) / f"trace-{safe}.jsonl"


class TraceBusy(RuntimeError):
    """Another recorder already owns this session's ledger.

    The ledger's own rule is one writer per task; two producers interleave lines
    and the chain stops parsing (measured, not theorized).  A second window on
    the same session therefore must not write — but it must also not disappear:
    it records the fact in a sidecar that `closure` reads.
    """


def _lock_impl() -> str:
    """Which locking primitive this platform has.  Injectable for tests.

    Patching `os.name` would be the obvious shortcut and is wrong: `pathlib`
    picks its flavour from `os.name`, so a Linux test that pretends to be
    Windows starts creating `WindowsPath` objects and fails for an unrelated
    reason.  One small seam is cheaper than that confusion.
    """

    return "msvcrt" if os.name == "nt" else "fcntl"


def _acquire_lock(path: Path) -> Any:
    """Hold an OS-level exclusive lock for the recorder's lifetime."""

    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+b")
    # `a+b` leaves the position at EOF.  msvcrt.locking() locks from the
    # *current* position, so two processes would lock different bytes and both
    # "succeed" — the exact failure the lock exists to prevent.  Seek first.
    handle.seek(0)
    try:
        if _lock_impl() == "msvcrt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        handle.close()
        raise TraceBusy(f"another recorder owns {path.name}") from exc
    return handle


@dataclass(frozen=True, slots=True)
class RecordResult:
    """What the append did, so the caller can tell a retry from a new fact."""

    written: bool
    duplicate: bool = False
    orphan_result: bool = False
    seq: int = 0


class TraceRecorder:
    """Append-only tee for one harness session."""

    def __init__(self, session: str, *, directory: Path | str | None = None) -> None:
        self.session = session
        self.path = trace_path(session, directory)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = _acquire_lock(self.path.with_suffix(".lock"))
        self._ledger = Ledger(self.path, session)
        self._started: set[str] = set()
        self._finished: set[str] = set()
        for event in self._ledger.read():
            if event.kind is EventKind.TOOL_STARTED:
                call_id = str((event.payload or {}).get("call_id") or "")
                if call_id:
                    self._started.add(call_id)
            elif event.kind is EventKind.TOOL_RECEIPT:
                receipt = (event.payload or {}).get("receipt") or {}
                call_id = str(receipt.get("call_id") or "")
                if call_id:
                    self._finished.add(call_id)

    # ── 记 ────────────────────────────────────────────────────────────

    def start(
        self,
        call_id: str,
        tool: str,
        args: Mapping[str, Any] | None = None,
        *,
        parent_id: str | None = None,
        actor: str = "harness",
    ) -> RecordResult:
        """Record a call *before* the harness executes it."""

        self._require_id(call_id)
        if call_id in self._started:
            return RecordResult(written=False, duplicate=True)
        event = self._ledger.append(
            EventKind.TOOL_STARTED,
            EventSource.LLM,
            {
                "call_id": call_id,
                "tool": tool,
                "args": _truncate_args(args or {}),
                "parent_id": parent_id,
                "actor": actor,
                "session": self.session,
            },
        )
        self._started.add(call_id)
        return RecordResult(written=True, seq=event.seq)

    def end(
        self,
        call_id: str,
        *,
        tool: str,
        status: str = "ok",
        exit_code: int | None = None,
        observation: str = "",
        error: str = "",
        started_at: float | None = None,
        ended_at: float | None = None,
    ) -> RecordResult:
        """Record the result.  A result without a start is still recorded, flagged."""

        self._require_id(call_id)
        if call_id in self._finished:
            return RecordResult(written=False, duplicate=True)
        orphan = call_id not in self._started
        finished = float(ended_at if ended_at is not None else time.time())
        receipt = ToolReceipt(
            receipt_id=f"trace-{call_id}",
            call_id=call_id,
            task_id=self.session,
            tool=tool,
            status=_status(status),
            exit_code=exit_code,
            started_at=float(started_at if started_at is not None else finished),
            ended_at=finished,
            error=error,
            observation=observation,
        )
        payload: dict[str, Any] = receipt_event_payload(receipt)
        if orphan:
            # Keep it: "a result arrived that no start explains" is exactly the
            # kind of hole a reader must not have to guess about.
            payload["trace"] = {"orphan_result": True}
        event = self._ledger.append(EventKind.TOOL_RECEIPT, EventSource.TOOL, payload)
        self._finished.add(call_id)
        return RecordResult(written=True, orphan_result=orphan, seq=event.seq)

    def gap(
        self,
        reason: str,
        *,
        missed: int = 0,
        from_ts: float | None = None,
        to_ts: float | None = None,
    ) -> RecordResult:
        """Say that a window was *not* recorded.  Fail-open must not mean silent."""

        event = self._ledger.append(
            EventKind.TRACE_GAP,
            EventSource.RUNTIME,
            {
                "session": self.session,
                "reason": reason,
                "missed": int(missed),
                "from": from_ts,
                "to": to_ts if to_ts is not None else time.time(),
            },
        )
        return RecordResult(written=True, seq=event.seq)

    def close(self) -> None:
        """Release the session lock so a later recorder can take over."""

        handle = getattr(self, "_lock", None)
        if handle is None:
            return
        try:
            if _lock_impl() == "msvcrt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        try:
            handle.close()
        finally:
            self._lock = None

    def note_busy(self, *, reason: str) -> None:
        """Say "this window could not record" without touching the owned ledger.

        Best effort by design: a sidecar that fails to write must not crash the
        harness, and `closure` treats a missing sidecar as "nothing to report".
        """

        sidecar = self.path.with_suffix(".gaps.jsonl")
        line = json.dumps(
            {"session": self.session, "reason": reason, "at": time.time()},
            ensure_ascii=False,
        )
        try:
            with sidecar.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        except OSError:
            return

    def _require_id(self, call_id: str) -> None:
        if not call_id:
            raise ValueError("call_id 不能为空：没有 id 就无法幂等，也无法配对 start/end")


def _status(raw: str) -> ReceiptStatus:
    try:
        return ReceiptStatus(str(raw))
    except ValueError:
        return ReceiptStatus.FAILED


#: 2000 was too small in practice: every heredoc hit it, and "some command was
#: cut somewhere" then poisoned the whole session's `changed_but_uncalled` — the
#: caveat stopped identifying anything. 20k keeps real commands whole while
#: still bounding the ledger.
ARGS_LIMIT = 20000


def _truncate_args(args: Mapping[str, Any], limit: int = ARGS_LIMIT) -> dict[str, Any]:
    """Keep the record bounded; the adapter is a hot path, not an archive."""

    out: dict[str, Any] = {}
    for key, value in args.items():
        if isinstance(value, str) and len(value) > limit:
            out[key] = value[:limit]
            out[f"{key}__truncated"] = len(value)
        else:
            out[key] = value
    return out


# ── 查 ────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class ClosureReport:
    session: str
    consistent: bool
    calls: int
    orphans: tuple[str, ...]
    orphan_results: tuple[str, ...]
    gaps: tuple[dict[str, Any], ...]
    unreadable: str
    changed_known: bool
    changed: tuple[str, ...]
    changed_but_uncalled: tuple[str, ...]
    called_but_unchanged: tuple[dict[str, Any], ...]
    #: Declared edits with no diff in this window that a commit *after the
    #: call* explains.  They landed; the baseline simply starts later.
    landed_before_base: tuple[dict[str, Any], ...] = ()
    #: Edits under the repository's own ``.git/``: ``git status`` never reports
    #: its own directory, so a diff cannot confirm or deny them.  Collected
    #: instead of accused — "invisible" is not "did not happen".
    unobservable: tuple[dict[str, Any], ...] = ()
    write_capable_calls: int = 0
    possibly_in_truncated_args: tuple[str, ...] = ()
    truncated_calls: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "session": self.session,
            "consistent": self.consistent,
            "calls": self.calls,
            "orphans": list(self.orphans),
            "orphan_results": list(self.orphan_results),
            "gaps": list(self.gaps),
            "unreadable": self.unreadable,
            "changed_known": self.changed_known,
            "changed": list(self.changed),
            "changed_but_uncalled": list(self.changed_but_uncalled),
            "called_but_unchanged": list(self.called_but_unchanged),
            "landed_before_base": list(self.landed_before_base),
            "unobservable": list(self.unobservable),
            "write_capable_calls": self.write_capable_calls,
            "possibly_in_truncated_args": list(self.possibly_in_truncated_args),
            "truncated_calls": self.truncated_calls,
            "limits": {
                "note": (
                    "比较的是「调用记录」与「工作区观测」两条通道。"
                    "调用记录证明发生过，不证明结果正确；"
                    "`changed_but_uncalled` 说明没有调用能解释这次改动，"
                    "但在有写能力的调用（bash 等）时，不能反推是谁写的。"
                    "历史上有参数被截断的调用时，未匹配的路径会进 "
                    "`possibly_in_truncated_args`——长会话可用 --since-seq "
                    "从干净点（例如 recorder 重启后的第一个 seq）开始评估。"
                ),
            },
        }


def closure(
    session: str,
    *,
    workspace: str | Path = ".",
    base: str | None = None,
    directory: Path | str | None = None,
    events: Iterable[Any] | None = None,
    since_seq: int = 0,
) -> ClosureReport:
    """Cross-check the call record against what the workspace actually shows."""

    from xenon.catalog.worktree import GitWorktreeProbe

    path = trace_path(session, directory)
    unreadable = ""
    if events is None:
        try:
            events = list(Ledger(path, session).read())
        except (LedgerError, OSError, ValueError) as exc:
            events = []
            unreadable = str(exc)
        # `Ledger.read()` skips lines it cannot parse.  A skipped line is a hole
        # in the record, so count it here instead of letting the reader assume
        # the session was short.
        unreadable = unreadable or _unparsable_lines(path)

    calls: dict[str, dict[str, Any]] = {}
    finished: set[str] = set()
    orphan_results: list[str] = []
    gaps: list[dict[str, Any]] = []
    named_text: list[str] = []
    write_capable = 0
    truncated_calls = 0

    for event in events:
        if since_seq and int(getattr(event, "seq", 0) or 0) <= since_seq:
            continue
        kind = getattr(getattr(event, "kind", None), "value", "")
        payload = dict(getattr(event, "payload", None) or {})
        if kind == EventKind.TOOL_STARTED.value:
            call_id = str(payload.get("call_id") or "")
            if call_id:
                calls[call_id] = {**payload, "_ts": _event_epoch(event)}
                args = payload.get("args") or {}
                named_text.extend(_strings(args))
                if any(str(key).endswith("__truncated") for key in args):
                    truncated_calls += 1
        elif kind == EventKind.TOOL_RECEIPT.value:
            receipt = payload.get("receipt") or {}
            call_id = str(receipt.get("call_id") or "")
            if call_id:
                finished.add(call_id)
                calls.setdefault(call_id, {}).setdefault("tool", receipt.get("tool"))
                if (payload.get("trace") or {}).get("orphan_result"):
                    orphan_results.append(call_id)
        elif kind == EventKind.TRACE_GAP.value:
            gaps.append(payload)

    probe = GitWorktreeProbe(str(workspace))
    changed = probe.changed_since(base) if base else probe.changed_since("")
    changed_known = changed is not None
    changed_tuple = tuple(sorted(changed or ()))

    changed_set = {_normalize(item, workspace) for item in changed_tuple}
    unexplained: list[str] = [
        item for item in changed_tuple if not _mentioned(item, named_text, workspace)
    ]

    mismatches: list[dict[str, Any]] = []
    landed_before_base: list[dict[str, Any]] = []
    unobservable: list[dict[str, Any]] = []
    for call_id, call in calls.items():
        tool = str(call.get("tool") or "")
        if tool in {"bash", "shell", "exec", "run"}:
            write_capable += 1
        if tool not in STRUCTURED_WRITERS:
            continue
        target = _target_path(call.get("args") or {})
        if not target or not changed_known:
            continue
        # The adapter records what the model sent (often an absolute path),
        # while git reports repo-relative names.  Comparing the two verbatim
        # accused three real edits of not happening; normalize first.
        normalized = _normalize(target, workspace)
        if call_id not in finished or normalized in changed_set:
            continue
        # No diff in this window is not the same as "the edit did not happen".
        # The change may have been committed before the baseline was taken:
        # the declaration carries a wall-clock time, git carries commit dates,
        # and the two were never compared.  Measured on a real session, this
        # accused ten edits that were already in main (#509).
        if _under_git_dir(normalized):
            unobservable.append(
                {"call_id": call_id, "tool": tool, "target": target}
            )
            continue
        stamp = calls[call_id].get("_ts")
        landed = (
            probe.commits_after(float(stamp), normalized)
            if isinstance(stamp, (int, float))
            else None
        )
        if landed:
            landed_before_base.append(
                {
                    "call_id": call_id,
                    "tool": tool,
                    "target": target,
                    "commit": landed[0][:12],
                }
            )
            continue
        mismatches.append({"call_id": call_id, "tool": tool, "target": target})

    # A truncated command can hide the path: "no call mentions it" would then be
    # an assertion about a region nobody read.  Split the bucket instead.
    possibly_truncated = unexplained if truncated_calls else []
    if truncated_calls:
        unexplained = []

    orphans = tuple(sorted(set(calls) - finished))
    consistent = (
        changed_known
        and not orphans
        and not orphan_results
        and not gaps
        and not unexplained
        and not possibly_truncated
        and not mismatches
        and not unreadable
    )
    gaps.extend(_sidecar_gaps(path))
    return ClosureReport(
        session=session,
        consistent=consistent,
        calls=len(calls),
        orphans=orphans,
        orphan_results=tuple(sorted(orphan_results)),
        gaps=tuple(gaps),
        unreadable=unreadable,
        changed_known=changed_known,
        changed=changed_tuple,
        changed_but_uncalled=tuple(unexplained),
        called_but_unchanged=tuple(mismatches),
        landed_before_base=tuple(landed_before_base),
        unobservable=tuple(unobservable),
        write_capable_calls=write_capable,
        possibly_in_truncated_args=tuple(possibly_truncated),
        truncated_calls=truncated_calls,
    )


def _sidecar_gaps(path: Path) -> list[dict[str, Any]]:
    sidecar = path.with_suffix(".gaps.jsonl")
    gaps: list[dict[str, Any]] = []
    try:
        lines = sidecar.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return gaps
    for line in lines:
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            gaps.append(item)
    return gaps


def _unparsable_lines(path: Path) -> str:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    bad = 0
    for line in lines:
        if not line.strip():
            continue
        try:
            json.loads(line)
        except ValueError:
            bad += 1
    return f"{bad} 行无法解析（被账本读取器跳过，不当作没有发生）" if bad else ""


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _strings(item)


def _normalize(path: str, workspace: str | Path) -> str:
    """Compare the way git names files, not the way the model typed them.

    Call args carry whatever the caller wrote (`D:/Xenon/xenon/trace.py`), while
    `changed_since` reports `xenon/trace.py`.  Comparing them verbatim accused
    three real edits of never happening.
    """

    raw = str(path or "").replace("\\", "/").strip()
    if raw.startswith("./"):
        raw = raw[2:]
    candidate = Path(raw)
    try:
        if candidate.is_absolute():
            return candidate.resolve(strict=False).relative_to(
                Path(workspace).resolve()
            ).as_posix()
    except (OSError, ValueError):
        return raw
    return raw


def _mentioned(item: str, named_text: list[str], workspace: str | Path) -> bool:
    target = _normalize(item, workspace)
    for text in named_text:
        if item in text:
            return True
        if _normalize(text, workspace) == target:
            return True
    return False


def _event_epoch(event: Any) -> float | None:
    """The event's wall-clock time, or None when it cannot be read.

    ``None`` must stay None: an edit with no timestamp cannot be compared with
    a commit, and guessing "now" would accuse work that merely predates the
    run.
    """

    raw = getattr(event, "ts", None)
    if isinstance(raw, (int, float)):
        return float(raw)
    text = str(raw or "")
    if not text:
        return None
    try:
        from datetime import datetime

        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _under_git_dir(normalized: str) -> bool:
    """Is this path inside a repository's own ``.git`` directory?

    ``git status`` and ``git diff`` never report their own directory, so every
    path under it is unobservable by construction.  Measured: five edits in a
    real session were written to ``.git/`` scratch files and then accused of
    "not landing" — the record was right and the probe could not see it.
    """

    parts = normalized.strip("/").split("/")
    return ".git" in parts[:-1]


def _target_path(args: Mapping[str, Any]) -> str:
    for key in ("path", "target", "file_path", "file"):
        value = args.get(key)
        if isinstance(value, str) and value:
            return value.replace("\\", "/")
    return ""


def render_closure(report: ClosureReport) -> str:
    verdict = "一致" if report.consistent else "不一致"
    lines = [
        f"会话      {report.session} · {report.calls} 次调用 · 判定：{verdict}",
    ]
    if report.unreadable:
        lines.append(f"记录     读不出：{report.unreadable}")
    if report.gaps:
        lines.append(f"缺口     {len(report.gaps)} 段未记录（fail-open 期间）")
    if report.orphans:
        lines.append(f"未收尾   {len(report.orphans)} 次调用只有开始没有结果（可能是崩溃）")
    if report.orphan_results:
        lines.append(f"无来源   {len(report.orphan_results)} 条结果没有对应的开始")
    if not report.changed_known:
        lines.append("工作区   无法读取改动（不是 git 仓库或无基线）")
    if report.unobservable:
        lines.append(
            f"看不见    {len(report.unobservable)} 条路径在 .git/ 下，git 不报告自己的目录，"
            "不能断言说改了没变"
        )
        for row in report.unobservable[:5]:
            lines.append(f"            {row['tool']} → {row['target']}")
    if report.landed_before_base:
        lines.append(
            f"已落地    {len(report.landed_before_base)} 条比基线早（有晚于调用的提交，"
            "不算「说改了没变」）"
        )
        for row in report.landed_before_base[:5]:
            lines.append(
                f"            {row['tool']} → {row['target']}（{row['commit']}）"
            )
    if report.called_but_unchanged:
        for row in report.called_but_unchanged:
            lines.append(
                f"说改了没变  {row['tool']} → {row['target']}（调用 {row['call_id']}）"
            )
    if report.changed_but_uncalled:
        lines.append(
            f"变了没调用  {len(report.changed_but_uncalled)} 个路径，没有任何调用提到："
        )
        for path in report.changed_but_uncalled[:10]:
            lines.append(f"            {path}")
        if len(report.changed_but_uncalled) > 10:
            lines.append(f"            …另有 {len(report.changed_but_uncalled) - 10} 个")
    if report.truncated_calls:
        lines.append(
            f"截断      {report.truncated_calls} 次调用的参数超过 {ARGS_LIMIT} 字符，"
            "下列路径可能在被砍掉的部分里，不能断言「没有调用提到」"
        )
        for path in report.possibly_in_truncated_args[:10]:
            lines.append(f"            {path}")
        if len(report.possibly_in_truncated_args) > 10:
            lines.append(f"            …另有 {len(report.possibly_in_truncated_args) - 10} 个")
    if report.write_capable_calls:
        lines.append(
            f"注意      有 {report.write_capable_calls} 次可写入的调用（bash 等），"
            "路径归属只能看参数文本，不能逐条归因"
        )
    return "\n".join(lines)


def to_json(report: ClosureReport) -> str:
    return json.dumps(report.to_dict(), ensure_ascii=False, indent=2, default=str)
