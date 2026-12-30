"""Earlier turns of this session, one record each, from the ledgers themselves.

The ledger is already the record of every turn; copying summaries into each new
turn would make a second, weaker copy of it.  Instead the model is told that
earlier turns exist and may pull them on demand (design doc §3.2: "only prefix
+ this turn" — context comes back through a read-only query, not through
something we precompute).

Two directories hold a session's turns: kernel tasks live in the REPL ledger
directory, conversational turns in its ``chat/`` subdirectory (see
``xenon/ledger/conversation.py``).  Both are scanned: a follow-up such as
"对上面的第一点" may just as well point at an explanation that never ran a tool,
and a kernel prompt that could not see that turn answered "上一轮内容不存在" in
a real session.

Only ledgers for the same session count as "this session"; without one, the
workspace is the fallback boundary: one global ledger directory holds tasks
from every project the user opened, and a project's history would otherwise be
polluted by another's.

Read a bounded window, verifying each full ledger before selecting the latest
run. Never join an old header to a new answer or promote an unverified prefix.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from typing import Iterator

from xenon.kernel.contracts import SessionTaskRecord
from xenon.ledger.events import Event, EventKind

#: How many earlier tasks a session keeps for the model to read back.
DEFAULT_SESSION_HISTORY = 5

_CLIP = 160
#: How much of an earlier answer the structured projection keeps.  The prompt
#: renders a shorter excerpt; ``get_state what="task"`` renders up to this.
ANSWER_CLIP = 4000

#: How many of the newest ledgers a lookup may open.  The real REPL directory
#: holds thousands of tasks from every project; scanning all of them cost ~1.6s
#: per run, and a session's own tasks are always among the most recent.  The
#: bound keeps the query O(1) in directory size instead of O(N).
_SCAN_LIMIT = 40


# Pool the previous head + tail budget across candidates. A large ledger
# must fit in the remaining window to be verified, never sample its edges.
_READ_BUDGET = _SCAN_LIMIT * (8 + 64) * 1024


@dataclass(frozen=True)
class _Turn:
    path: Path
    events: tuple[Event, ...]
    objective: str
    mode: str
    status: str
    answer: str

    def record(self) -> SessionTaskRecord:
        return SessionTaskRecord(
            task_id=self.path.stem, objective=self.objective, status=self.status,
            answer=_clip_answer(self.answer), ledger=str(self.path),
        )


def _turns(
    paths: list[Path], *, workspace: str = "", session_id: str = ""
) -> Iterator[_Turn]:
    """One verified snapshot per candidate, newest run only."""
    from xenon.ledger.projections import delivery_record, latest_run_events
    from xenon.ledger.store import LedgerError, read_events

    remaining = _READ_BUDGET
    for path in paths:
        try:
            size = path.stat().st_size
            if size > remaining:
                continue
            remaining -= size
            events = latest_run_events(tuple(read_events(path)))
        except (LedgerError, OSError):
            continue
        start = next((e.payload for e in events if e.kind is EventKind.TASK_STARTED), {})
        objective = str(start.get("user_objective") or start.get("objective") or "").strip()
        if not objective:
            continue
        if session_id:
            if start.get("session_id") != session_id:
                continue
        elif workspace and not _same_workspace(workspace, str(start.get("workspace") or "")):
            continue
        delivered = delivery_record(events)
        final = next((e.payload for e in reversed(events) if e.kind is EventKind.FINALIZED), {})
        yield _Turn(
            path, events, objective, str(start.get("mode") or ""),
            str(final.get("evidence_status") or "") if delivered else "",
            str(delivered.get("answer") or "").strip(),
        )


def _clip(text: str, limit: int = _CLIP) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _same_workspace(left: str, right: str) -> bool:
    try:
        return os.path.normcase(os.path.normpath(left)) == os.path.normcase(
            os.path.normpath(right)
        )
    except (TypeError, ValueError):
        return left == right


def _ledger_dirs(directory: Path) -> list[Path]:
    """The directories that hold this session's ledgers.

    Kernel tasks sit in the ledger directory itself; direct-chat turns sit in
    its ``chat/`` subdirectory.  A caller whose own ledger is a chat record
    (``.../chat/chat-*.jsonl``) also needs the parent, or it could see neither
    the tasks nor its own session's earlier chats.
    """

    dirs = [directory]
    chat_dir = directory / "chat"
    dirs.append(chat_dir)
    if directory.name == "chat":
        dirs.append(directory.parent)
    return dirs


def _candidates(
    ledger_path: Path | str | None,
) -> tuple[Path, list[Path]]:
    """(current ledger, newest-first siblings across both dirs) or [].

    Scan errors degrade to an empty window: a prompt section is an aid, and a
    locked directory must not fail the turn.
    """

    if ledger_path is None:
        return Path(), []
    current = Path(ledger_path)
    # ``Path.resolve()`` per file is a filesystem round-trip on Windows; with
    # thousands of ledgers in the directory it dominated the whole lookup.
    # Normalised absolute paths identify the same file without touching disk.
    current_key = os.path.normcase(os.path.abspath(str(current)))
    candidates: list[Path] = []
    seen: set[str] = set()
    for directory in _ledger_dirs(current.parent):
        try:
            items = list(directory.glob("*.jsonl"))
        except OSError:
            continue
        for item in items:
            key = os.path.normcase(os.path.abspath(str(item)))
            if key == current_key or key in seen:
                continue
            seen.add(key)
            candidates.append(item)
    try:
        candidates.sort(key=lambda item: item.stat().st_mtime, reverse=True)
    except OSError:
        return current, []
    return current, candidates


def recent_tasks(
    ledger_path: Path | str | None,
    *,
    workspace: str = "",
    session_id: str = "",
    limit: int = DEFAULT_SESSION_HISTORY,
) -> tuple[SessionTaskRecord, ...]:
    """The last ``limit`` tasks before the current one, newest first.

    ``session_id`` is the authoritative boundary: one conversation, not one
    directory.  Without it (a host that has no conversation) the workspace is
    the best available boundary, and a task from another workspace is skipped.

    Each record keeps a bounded answer excerpt (``ANSWER_CLIP``) plus the
    ledger path, so the model can read the full evidence through the ledger
    instead of being told a turn never happened.
    """

    _, candidates = _candidates(ledger_path)
    turns = _turns(candidates[:_SCAN_LIMIT], workspace=workspace, session_id=session_id)
    return tuple(turn.record() for turn in islice(turns, max(0, limit)))


def _clip_answer(answer: str) -> str:
    answer = answer.strip()
    if len(answer) <= ANSWER_CLIP:
        return answer
    return answer[: ANSWER_CLIP - 1] + "…"


def active_goal(
    ledger_path: Path | str | None,
    *,
    workspace: str = "",
    session_id: str = "",
) -> str | None:
    """The session's current working goal, projected from the ledgers alone.

    This is the ledger replacement for the legacy ``goal/opened``/``goal/paused``
    event chain: the goal is the objective of the most recent *substantive* turn
    — one that ran as a task, not a chat/explain turn.  A chat turn never
    displaces it, so a session that interleaves a task, some chatter, and a
    "继续" still points back at the task.  Because the projection reads the same
    ledgers the kernel already writes, there is no second copy to drift out of
    sync with.
    """

    if ledger_path is None:
        return None
    current, candidates = _candidates(ledger_path)
    # Newest first, including the passed ledger (the current turn has not been
    # recorded yet, so the "most recent" is the ledger it is looking back from).
    for turn in _turns([current, *candidates[:_SCAN_LIMIT]], workspace=workspace, session_id=session_id):
        if turn.mode != "chat":
            return turn.objective
    return None


def _session_turns(
    ledger_path: Path | str | None, *, workspace: str = "", session_id: str = ""
) -> list[_Turn]:
    """Verified session snapshots, oldest first."""
    if ledger_path is None:
        return []
    current, candidates = _candidates(ledger_path)
    turns = list(_turns([current, *candidates[:_SCAN_LIMIT]], workspace=workspace, session_id=session_id))
    turns.reverse()
    return turns


def artifacts_after_turn(
    ledger_path: Path | str | None,
    *,
    workspace: str = "",
    session_id: str = "",
    turn: int,
) -> list[str]:
    """File paths written in this session's turns *after* the ``turn``-th one.

    Each turn is one ledger (a task or a chat record).  The first ``turn``
    ledgers are skipped; the rest are opened and their ``fs_write`` effect
    paths collected, in turn order and without duplicates.  ``/rewind`` lists
    these to tell the user which files the rolled-back turns produced — from
    the same ledgers the kernel writes, not the legacy session event log.
    """

    if ledger_path is None or turn < 0:
        return []
    from xenon.ledger.projections import project_task_state
    out: list[str] = []
    seen: set[str] = set()
    for snapshot in _session_turns(
        ledger_path, workspace=workspace, session_id=session_id
    )[turn:]:
        try:
            artifacts = project_task_state(snapshot.events).get(
                "artifacts"
            )
        except Exception:  # noqa: BLE001 — a locked/corrupt sibling must not fail the listing
            continue
        for path in artifacts or ():
            if path and path not in seen:
                seen.add(path)
                out.append(path)
    return out


def _fold_ledger(turn: _Turn) -> dict | None:
    """One turn's structured archive from its ledger's projection."""
    from xenon.ledger.projections import project_task_state

    try:
        state = project_task_state(turn.events)
    except Exception:  # noqa: BLE001 — a malformed effect cannot blank the archive
        return None
    return {
        "objective": turn.objective[:80],
        "outcome": turn.answer[:120],
        "status": turn.status,
        "artifacts": list(state.get("artifacts") or ())[:8],
        "tests": state.get("tests") or [],
        "commits": state.get("commits") or [],
        "pushes": state.get("pushes") or [],
    }


def build_turn_archives(
    ledger_path: Path | str | None,
    *,
    workspace: str = "",
    session_id: str = "",
    keep_last: int = 6,
    max_turns: int = 40,
) -> list[dict]:
    """Fold a session's older turns into structured archives, no LLM.

    The ledger replacement for the legacy session-event archiver: every turn is
    one ledger, so older turns are folded into ``{objective, outcome, status,
    artifacts, tests, commits, pushes}`` by projection.  The last ``keep_last``
    turns stay verbatim (they are the context the manager keeps raw); the rest,
    up to ``max_turns``, become one record each, oldest first.
    """

    ledgers = _session_turns(
        ledger_path, workspace=workspace, session_id=session_id
    )
    older = ledgers[:-keep_last] if keep_last > 0 else ledgers
    records: list[dict] = []
    for turn in older[:max_turns]:
        record = _fold_ledger(turn)
        if record:
            records.append(record)
    return records


def render_archive_block(records: list[dict], budget: int = 1200) -> str:
    """Render archives as one compact, bounded context block."""

    if not records:
        return ""
    lines = ["## 早期回合归档（结构化）"]
    used = len(lines[0])
    for index, record in enumerate(records, start=1):
        parts: list[str] = []
        if record.get("objective"):
            parts.append(f"目标={record['objective'][:50]}")
        if record.get("artifacts"):
            parts.append("产物:" + ",".join(record["artifacts"][:4]))
        if record.get("tests"):
            parts.append(f"测试:{len(record['tests'])}组")
        if record.get("commits"):
            parts.append(f"提交:{len(record['commits'])}")
        if record.get("pushes"):
            parts.append(f"推送:{len(record['pushes'])}")
        if record.get("outcome"):
            parts.append(f"结果={record['outcome'][:60]}")
        if record.get("status"):
            parts.append(record["status"])
        line = f"- [T{index}] " + " | ".join(parts)
        if used + len(line) + 1 > budget and index > 1:
            break
        lines.append(line)
        used += len(line) + 1
    return "\n".join(lines)


def task_record(
    ledger_path: Path | str | None,
    task_id: str,
) -> SessionTaskRecord | None:
    """One earlier task by id (its ledger's stem), or ``None``.

    The id is a file stem, never a path: a request that tries to walk out of
    the ledger directory finds nothing.
    """

    if ledger_path is None:
        return None
    task_id = task_id.strip()
    if not task_id or task_id != Path(task_id).name:
        return None
    candidate = None
    for directory in _ledger_dirs(Path(ledger_path).parent):
        probe = directory / f"{task_id}.jsonl"
        try:
            if probe.is_file():
                candidate = probe
                break
        except OSError:
            continue
    if candidate is None:
        return None
    turn = next(_turns([candidate]), None)
    return turn.record() if turn else None


def record_line(record: SessionTaskRecord) -> str:
    """One clipped line for a projection record."""

    line = f"{record.task_id} · {_clip(record.objective)}"
    if record.status:
        line += f" → {record.status}"
    if record.answer:
        line += f" · {_clip(record.answer)}"
    return line


def recent_task_lines(
    ledger_path: Path | str | None,
    *,
    workspace: str = "",
    session_id: str = "",
    limit: int = DEFAULT_SESSION_HISTORY,
) -> tuple[str, ...]:
    """The last ``limit`` tasks, one clipped line each (newest first)."""

    return tuple(
        record_line(record)
        for record in recent_tasks(
            ledger_path, workspace=workspace, session_id=session_id, limit=limit
        )
    )


__all__ = [
    "ANSWER_CLIP",
    "DEFAULT_SESSION_HISTORY",
    "active_goal",
    "artifacts_after_turn",
    "build_turn_archives",
    "recent_task_lines",
    "recent_tasks",
    "record_line",
    "render_archive_block",
    "task_record",
]
