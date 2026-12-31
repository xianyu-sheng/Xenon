"""Read-only queries behind the local dashboard.

The dashboard is a *view* of the same session the terminal drives.  It must not
become a second source of truth: every answer here is derived from facts the
session already produced — the last run's result, its ledger file, the
workspace, and the stores the REPL owns.  Nothing in this module writes, runs
tools, or changes kernel state.

Each method returns a plain dict; the host puts it on the wire with
``<query>.result``.  A query that cannot answer returns an ``error`` key rather
than raising: a broken panel must never take the session down with it.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from collections import deque
from dataclasses import asdict, dataclass, is_dataclass
from pathlib import Path
from typing import Any, Mapping

from xenon.utils.sensitive import CREDENTIAL_NAME_PATTERNS, SYSTEM_PATHS, classify_path

__all__ = ["DashboardQueries"]

#: Hard ceilings: a panel is a view, not a bulk export.
MAX_DIFF_BYTES = 200_000
MAX_DIFF_FILES = 100
MAX_LEDGER_EVENTS = 500
MAX_DEBT_ROWS = 20
_EVIDENCE_GROUP = {
    "tool_receipt": "facts", "tool_interrupted": "facts",
    "step_verdict": "verdicts", "step_verified": "verdicts",
    "claim_proposed": "claims", "claim_resolved": "claims",
}
MAX_MEMORIES = 200
GIT_TIMEOUT = 8.0


def _loop_label(repl: Any) -> str:
    """The one loop, described by the phases it runs.

    Reads the same formatter as ``/mode`` and the status bar so the panel
    cannot disagree with the terminal.  An unreadable registry returns the
    bare label rather than inventing phases.
    """

    from xenon.modes import describe_loop

    return describe_loop()


def _jsonable(value: Any, *, depth: int = 0) -> Any:
    """Coerce kernel objects into something ``json.dumps`` accepts.

    Event payloads are mostly plain dicts, but verdicts and claims are frozen
    dataclasses.  A panel that shows a dataclass as ``<object at 0x…>`` is
    useless, and one that crashes the host is worse.
    """

    if depth > 6:
        return str(value)
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    # Enums first: ``str`` subclasses (EventKind, EvidenceStatus) are plain
    # strings to json, but Path-like and dataclass values are not.
    if not isinstance(value, str) and hasattr(value, "value"):  # noqa: SIM102
        inner = value.value
        if isinstance(inner, (str, int, float, bool)):
            return inner
    if is_dataclass(value) and not isinstance(value, type):
        try:
            return _jsonable(asdict(value), depth=depth + 1)
        except Exception:  # noqa: BLE001 — slots/dataclass edge cases
            return str(value)
    if isinstance(value, Mapping):
        return {str(k): _jsonable(v, depth=depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_jsonable(item, depth=depth + 1) for item in value]
    if isinstance(value, Path):
        return str(value)
    if hasattr(value, "value") and isinstance(value.value, (str, int)):
        return value.value
    return str(value)


#: Events that only say "the loop moved on", or restate a fact the row above
#: already carries.  They are the ledger's spine — essential to replay — and
#: noise to a reader asking what a turn actually did (#441).  A view hides
#: them and reports the count; the ledger itself is untouched.
_HIDDEN_KINDS = frozenset(
    {
        "state_transition",
        "model_usage",
        "thought",
        "session_context",
        "workspace_probed",
        "workspace_layout",
        "intake_recorded",
        "step_verified",
        "step_closed",
    }
)


def _fold_bookkeeping(
    events: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Hide bookkeeping events from a reading view; return what was hidden.

    Hiding is *reported*, never silent: the caller prints "折叠 N 条（按 kind
    计数）" so a reader can see that the record has more in it.  A verdict that
    is not ``satisfied`` is never hidden — that is the reason to open the table.
    """

    rows: list[dict[str, Any]] = []
    hidden: dict[str, int] = {}
    for event in events:
        kind = str(event.get("kind"))
        payload = event.get("payload") or {}
        drop = kind in _HIDDEN_KINDS or (
            kind == "step_verdict" and str(payload.get("status")) == "satisfied"
        )
        if drop:
            hidden[kind] = hidden.get(kind, 0) + 1
            continue
        rows.append(event)
    return rows, hidden

#: Reading a file is cheap and reversible; reading *these* is the event you
#: actually wanted to see.  A credential read is a privacy event wherever it
#: lives, a system-path read is a boundary event.  The lists themselves live in
#: :mod:`xenon.utils.sensitive` (#449) so the write blacklist and this view
#: cannot drift apart; the aliases keep the old names importable.
_SENSITIVE_NAME_RE = CREDENTIAL_NAME_PATTERNS
_SENSITIVE_SYSTEM_TOKENS = SYSTEM_PATHS


def _is_sensitive_path(path: Any, workspace: Any) -> str:
    """Why a path is worth attention: credential, system, or outside the box."""

    return classify_path(str(path or ""), workspace=str(workspace) if workspace else None)


#: Receipt effect types that can change the world, versus ones that only look.
_EFFECT_SIGNALS = frozenset({"fs_write", "fs_delete", "vcs_push", "network", "opaque"})
_READ_SIGNALS = frozenset({"read", "search", "tool_discovery"})

#: Attention order inside a step: what could change the world or what the
#: harness disagreed with comes first; a read is a counter, not a row.
_SIGNAL_RANK = {"sensitive": 0, "disagree": 0, "effect": 0, "neutral": 1, "read": 2}


def _event_signal(event: dict[str, Any], workspace: Any) -> str:
    """Classify one event by how much attention it deserves (#441)."""

    kind = str(event.get("kind"))
    payload = event.get("payload") or {}
    if kind == "tool_receipt":
        receipt = payload.get("receipt") or {}
        effects = receipt.get("effects") or []
        paths: list[Any] = []
        for effect in effects:
            if not isinstance(effect, dict):
                continue
            paths.extend(effect.get("paths") or ())
            if effect.get("path"):
                paths.append(effect.get("path"))
        for path in paths:
            if _is_sensitive_path(path, workspace):
                return "sensitive"
        status = str(receipt.get("status") or "")
        declared = {str(item) for item in receipt.get("declared_effects") or ()}
        observed = {str(item) for item in receipt.get("observed_effects") or ()}
        if status and status != "ok":
            return "disagree"
        if observed - declared:
            return "disagree"
        types = {str(effect.get("type")) for effect in effects if isinstance(effect, dict)}
        if types & _EFFECT_SIGNALS:
            return "effect"
        if types & _READ_SIGNALS or not types:
            return "read"
        return "neutral"
    if kind == "policy_decision":
        return "neutral" if str(payload.get("kind")) in {"allow", "allowed"} else "disagree"
    if kind == "control_decision":
        return "neutral" if str(payload.get("decision")) in {"continue", ""} else "disagree"
    if kind in {"debt_opened", "tool_interrupted", "ledger_repaired"}:
        return "disagree"
    if kind in {"claim_resolved", "step_verdict"}:
        status = str(payload.get("status") or "")
        return "neutral" if status in {"satisfied", "resolved", "supported", ""} else "disagree"
    return "neutral"


def _collapse_reads(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rank by signal, then fold the read rows into one counted line."""

    reads = [event for event in events if str(event.get("signal")) == "read"]
    kept = [event for event in events if str(event.get("signal")) != "read"]
    kept.sort(key=lambda item: (_SIGNAL_RANK.get(str(item.get("signal")), 1), int(item.get("seq") or 0)))
    if reads:
        files: list[str] = []
        for event in reads:
            payload = (event.get("payload") or {}).get("receipt") or {}
            for effect in payload.get("effects") or ():
                if isinstance(effect, dict) and effect.get("path"):
                    path = str(effect["path"])
                    if path not in files:
                        files.append(path)
        kept.append(
            {
                "seq": reads[0].get("seq"),
                "kind": "reads",
                "signal": "read",
                "count": len(reads),
                "files": files[:8],
                "file_count": len(files),
                "ts": reads[-1].get("ts", ""),
                "payload": {"count": len(reads), "files": files[:8], "file_count": len(files)},
            }
        )
    return kept



def _group_by_step(
    events: list[dict[str, Any]],
    workspace: Any = None,
    *,
    rank: bool = True,
    visible_seqs: set[int] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Bucket a turn's events by the step that produced them.

    A turn is a handful of steps; a step is where the reader's question lives
    ("这一步做了什么、算不算数").  Events that belong to no step (task header,
    plan, delivery) are returned separately so they stay at the top instead of
    being filed under a step they did not come from.
    """

    steps: list[dict[str, Any]] = []
    index: dict[str, dict[str, Any]] = {}
    loose: list[dict[str, Any]] = []
    for event in events:
        event["signal"] = _event_signal(event, workspace)
        step_id = str(event.get("step_id") or "")
        if not step_id:
            if visible_seqs is None or event["seq"] in visible_seqs:
                loose.append(event)
            continue
        bucket = index.get(step_id)
        if bucket is None:
            bucket = {"step_id": step_id, "events": []}
            index[step_id] = bucket
            steps.append(bucket)
        bucket["events"].append(event)

    for bucket in steps:
        # Counts describe what the step actually did; the display list may hide
        # the read rows, but "工具 3" must not become "工具 1" because of it.
        raw_events = bucket["events"]
        counts: dict[str, int] = {}
        for event in raw_events:
            kind = str(event.get("kind"))
            counts[kind] = counts.get(kind, 0) + 1
        # A presentation filter must never change the step verdict. Compute
        # it from the entire requested window, including satisfied checks.
        visible = [
            event for event in raw_events
            if visible_seqs is None or event["seq"] in visible_seqs
        ]
        bucket["events"] = _collapse_reads(visible) if rank else visible
        verdicts = {
            str((event.get("payload") or {}).get("status") or "")
            for event in raw_events
            if str(event.get("kind")) == "step_verdict"
        }
        statuses = {item for item in verdicts if item}
        if "violated" in statuses:
            status = "violated"
        elif statuses - {"satisfied"}:
            status = "unsatisfied"
        elif statuses:
            status = "satisfied"
        else:
            status = ""
        tools = sum(
            counts.get(kind, 0)
            for kind in ("tool_receipt", "tool_interrupted")
        )
        bucket["counts"] = counts
        bucket["tools"] = tools
        bucket["status"] = status
        bucket["first_seq"] = raw_events[0].get("seq")
        bucket["last_seq"] = raw_events[-1].get("seq")
    return steps, loose


@dataclass(frozen=True)
class _LedgerView:
    """One read per panel. Never cache a view across requests."""

    path: Path | None
    events: tuple[Any, ...]
    chain: dict[str, Any] | None
    result: Mapping[str, Any]

    def evidence(self) -> dict[str, Any]:
        from xenon.report import snapshot_problem

        warning = snapshot_problem(self.result.get("snapshot", {}))
        if self.path and not self.chain:
            warning = "没有可读的账本"
        elif self.chain and not self.chain["valid"]:
            warning = self.chain["reason"] or "账本校验失败"
        return {
            "status": self.result.get("evidence_status", "未报告"),
            "accepted": self.result.get("accepted"),
            **({"error": warning} if warning else {}),
        }


class DashboardQueries:
    """Answers for the dashboard's read-only query frames."""

    def __init__(self, host: Any) -> None:
        self.host = host

    # ── plumbing ───────────────────────────────────────────────────
    @property
    def cwd(self) -> Path:
        return Path(getattr(self.host, "cwd", Path.cwd()))

    @property
    def repl(self) -> Any:
        return getattr(self.host, "repl", None)

    @property
    def last_run(self) -> Any:
        return getattr(self.host, "last_run", None)

    @property
    def ledger_path(self) -> Path | None:
        path = getattr(self.host, "last_ledger", None)
        if path is None:
            run = self.last_run
            path = getattr(run, "ledger_path", None)
        return Path(path) if path is not None else None

    def _ledger_view(self) -> _LedgerView:
        from xenon.ledger.projections import latest_run_events
        from xenon.repl.kernel_evidence import kernel_recorded_result

        path = self.ledger_path
        if path is None:
            return _LedgerView(None, (), None, {})
        ledger = self._open_ledger(path)
        if ledger is None:
            return _LedgerView(path, (), None, {})
        chain = self._chain_report(ledger)
        if not chain["valid"]:
            return _LedgerView(path, (), chain, {})
        events = latest_run_events(ledger.read())
        result = kernel_recorded_result(path, ledger.task_id, events)
        return _LedgerView(path, events, chain, result)

    def _debt(self, view: _LedgerView) -> tuple[list[dict[str, Any]], int | None]:
        from xenon.ledger.projections import open_debt_events

        run = self.last_run
        hints = {}
        if (
            view.chain and view.chain.get("valid") and view.chain.get("last_hash")
            and getattr(run, "ledger_hash", None) == view.chain["last_hash"]
            and getattr(run, "ledger_path", None) == view.path
        ):
            hints = {
                item.obligation.id: item
                for item in getattr(getattr(run, "result", None), "debt", ()) or ()
            }
        rows = []
        if view.path and not (view.chain and view.chain["valid"]):
            return [], None
        pending = open_debt_events(view.events)
        for event in pending[:MAX_DEBT_ROWS]:
            row = event.payload or {}
            key = str(row.get("obligation_id") or "")
            item = hints.get(key)
            rows.append({
                "obligation_id": key,
                "kind": str(row.get("kind") or ""),
                "target": str(row.get("target") or ""),
                "reason": str(row.get("reason") or key or "?"),
                "attempts": row.get("attempts"),
                **({
                    "next_action": str(item.next_action or ""),
                    "acceptable": bool(item.acceptable),
                    "user_accepted": bool(item.user_accepted),
                } if item else {}),
            })
        return rows, len(pending)

    def _open_ledger(self, path: Path | None = None) -> Any:
        path = path or self.ledger_path
        if path is None or not path.exists():
            return None
        from xenon.ledger.store import Ledger

        # The panel opens whichever ledger the last turn wrote — a chat turn
        # writes the conversation ledger (``chat-*``) while ``last_run`` may
        # still point at the previous kernel run (``repl-*``/``task-*``).
        # Passing that run's ``task_id`` here made ``Ledger.verify()`` fail with
        # "task_id mismatch" for every panel that projects the chat ledger, so
        # ``plan()``/``evidence.chain`` reported a corrupt chain after any chat
        # turn.  The events carry their own task_id; let ``open`` infer it
        # instead of guessing from a possibly-unrelated run.
        try:
            return Ledger.open(path)
        except Exception:  # noqa: BLE001 — an unreadable ledger is a panel state
            return None

    def _git(self, *args: str) -> str | None:
        """Run one read-only git command inside the workspace.

        ``stdin`` is closed on purpose.  The host's stdin is the NDJSON pipe
        the front-end writes frames to — and a child that inherits it while the
        host loop is blocked reading that same pipe can deadlock: every git
        call then sat until ``GIT_TIMEOUT`` and the panel timed out first.
        A read-only query has no business reading the user's input stream.
        """

        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"}
        try:
            proc = subprocess.run(
                ["git", "-C", str(self.cwd), *args],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=GIT_TIMEOUT,
                check=False,
                stdin=subprocess.DEVNULL,
                env=env,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if proc.returncode != 0:
            return None
        return proc.stdout

    # ── shared facts ───────────────────────────────────────────────
    def _working_memory(self) -> dict[str, Any]:
        context = getattr(self.repl, "ctx_mgr", None)
        getter = getattr(context, "get_working_memory", None)
        if not callable(getter):
            return {}
        try:
            return dict(getter() or {})
        except Exception:  # noqa: BLE001 — memory is optional
            return {}

    def _session_paths(self) -> tuple[list[str], list[str]]:
        memory = self._working_memory()
        return (
            [str(item) for item in list(memory.get("session_created_files") or [])],
            [str(item) for item in list(memory.get("session_modified_files") or [])],
        )

    def _delivery(self, view: _LedgerView) -> dict[str, Any] | None:
        """Only the selected run can supply a commit or delivered paths."""
        from xenon.ledger.projections import delivery_record

        raw = delivery_record(view.events).get("finalize")
        finalize = raw if isinstance(raw, Mapping) else {}
        commit = finalize.get("commit") or view.result.get("finalize_sha")
        verified = [str(item) for item in list(finalize.get("verified_paths") or [])]
        unverified = [str(item) for item in list(finalize.get("unverified_paths") or [])]
        attributed = [str(item) for item in list(finalize.get("attributed_paths") or [])]
        if not commit and not verified and not unverified and not attributed:
            return None
        return {
            "commit": str(commit) if commit else None,
            "verified_paths": verified,
            "unverified_paths": unverified,
            "attributed_paths": attributed,
        }

    def _covers(self, path: str, candidates: list[str]) -> bool:
        # A basename match cannot distinguish a.txt from src/a.txt.
        target = self.cwd / path
        return any(self.cwd / candidate == target for candidate in candidates)

    def _in_worktree(self) -> bool:
        return (self._git("rev-parse", "--is-inside-work-tree") or "").strip() == "true"

    def _dirty_files(self) -> list[dict[str, str]] | None:
        # Porcelain -z preserves whitespace. Renames and copies have a second
        # NUL-terminated field containing the original path.
        # Porcelain paths are rooted at the repository, even if Xenon was
        # launched in a subdirectory. Only inspect the selected workspace.
        prefix = self._git("rev-parse", "--show-prefix")
        if prefix is None:
            return None
        prefix = prefix.removesuffix("\n")
        raw = self._git("status", "--porcelain=v1", "-z", "--", ".")
        if raw is None:
            return None
        entries = iter(raw.split("\0"))
        files = []
        for entry in entries:
            if len(entry) < 4:
                continue
            item = {"status": entry[:2].strip(), "path": entry[3:].removeprefix(prefix)}
            if "R" in entry[:2] or "C" in entry[:2]:
                item["previous_path"] = next(entries, "").removeprefix(prefix)
            files.append(item)
        return files

    # ── the panels ─────────────────────────────────────────────────
    def snapshot(self, *, grid: bool = False) -> dict[str, Any]:
        """Everything a first paint needs, in one round trip."""

        host = self.host
        facts: dict[str, Any] = {}
        status_facts = getattr(host, "_status_facts", None)
        if callable(status_facts):
            try:
                facts = dict(status_facts() or {})
            except Exception:  # noqa: BLE001 — a status panel may omit facts
                facts = {}
        models: list[str] = []
        current = getattr(host, "_current_models", None)
        if callable(current):
            try:
                models = [str(m) for m in current()]
            except Exception:  # noqa: BLE001
                models = []
        view = self._ledger_view()
        ledger = view.path
        rows, total = self._debt(view)
        return {
            "cwd": str(self.cwd),
            "models": models,
            # The panel shows the loop and its phases, not the internal preset
            # name: a "mode" the user cannot switch is not a fact worth showing.
            "mode": _loop_label(self.repl),
            "turn": {
                "id": str(getattr(host, "turn", "") or ""),
                "objective": str(getattr(host, "turn_objective", "") or ""),
                "running": bool(
                    getattr(host, "turn_thread", None) is not None
                    and getattr(host.turn_thread, "is_alive", lambda: False)()
                ),
                "elapsed_s": (
                    round(
                        max(
                            0.0,
                            time.time() - float(getattr(host, "turn_started_at", 0.0)),
                        ),
                        1,
                    )
                    if getattr(host, "turn_started_at", 0.0)
                    else 0.0
                ),
            },
            "status": _jsonable(facts),
            "ledger": str(ledger) if ledger else None,
            "evidence": view.evidence(),
            "debt": rows,
            "debt_total": total,
            **({"grid": self._grid(view)} if grid else {}),
            "delivery": self._delivery(view),
            "approvals": [
                str(getattr(item, "message_id", ""))
                for item in list(getattr(host, "_pending", {}).values())
                if not getattr(item, "settled", None) or not item.settled.is_set()
            ],
            "prompts": [
                str(message_id)
                for message_id, event in list(
                    getattr(host, "_prompt_waiters", {}).items()
                )
                if not event.is_set()
            ],
        }

    def _grid(self, view: _LedgerView) -> dict[str, Any]:
        """Bound the grid payload and use the same verified events for all cells."""
        counts = {"facts": 0, "verdicts": 0, "claims": 0}
        for event in view.events:
            group = _EVIDENCE_GROUP.get(event.kind.value)
            if group:
                counts[group] += 1
        try:
            diff = self.diff(view)
            preview = {
                "files": diff["files"][:6],
                "listed": len(diff["files"]),
                "truncated": diff.get("truncated", False),
                "baseline_count": diff["baseline_count"],
                "diff": "\n".join(diff["diff"].split("\n", 10)[:10]),
                "error": diff.get("error"),
            }
        except Exception as exc:  # noqa: BLE001 — a Git error affects only its cell
            preview = {"error": str(exc)}
        return {
            "chain": view.chain,
            "counts": counts,
            "events": [{"seq": e.seq, "kind": e.kind.value} for e in view.events[-6:]],
            "diff": preview,
        }

    def _origin(self, path: str, created: list[str], modified: list[str]) -> str:
        if self._covers(path, created):
            return "created"
        if self._covers(path, modified):
            return "modified"
        return "baseline"

    def workspace(self, *, git_only: bool = False) -> dict[str, Any]:
        """Branch, head and the files this session (or git) says changed."""

        is_git = self._in_worktree()
        branch = head = None
        if is_git:
            branch = (self._git("rev-parse", "--abbrev-ref", "HEAD") or "").strip() or None
            head = (self._git("rev-parse", "--short", "HEAD") or "").strip() or None
        entries = self._dirty_files() if is_git else None
        dirty = entries or []
        created, modified = self._session_paths()
        for item in dirty:
            item["origin"] = self._origin(item["path"], created, modified)
        baseline = [item for item in dirty if item["origin"] == "baseline"]
        view = None if git_only else self._ledger_view()
        return {
            "cwd": str(self.cwd),
            "is_git": is_git,
            "branch": branch,
            "head": head,
            "dirty": dirty[:200],
            "dirty_count": len(dirty) if entries is not None else None,
            "baseline": baseline[:200],
            "baseline_count": len(baseline) if entries is not None else None,
            "session_created": _jsonable(created),
            "session_modified": _jsonable(modified),
            **({
                "delivery": self._delivery(view),
                "ledger": str(view.path) if view.path else None,
            } if view else {}),
        }

    def diff(self, view: _LedgerView | None = None) -> dict[str, Any]:
        """The workspace diff behind the answer, bounded and read-only."""

        is_git = self._in_worktree()
        dirty = self._dirty_files() if is_git else None
        if dirty is None:
            return {
                "files": [],
                "diff": "",
                "baseline": [],
                "baseline_count": 0,
                "delivery": None,
                "error": "无法读取 git 改动" if is_git else "未检测到可用的 git 工作区",
            }
        files = dirty[:MAX_DIFF_FILES]
        paths = [item["path"] for item in files if item["status"] != "??"]
        paths.extend(item["previous_path"] for item in files if item.get("previous_path"))
        patch = ""
        if paths:
            args = ["--literal-pathspecs", "diff", "--relative", "--no-color", "--no-ext-diff", "--no-textconv"]
            # Show the net change including staged edits. An unborn branch
            # has no HEAD; show its index and working tree in sequence.
            if self._git("rev-parse", "--verify", "HEAD"):
                patch = self._git(*args, "HEAD", "--", *paths) or ""
            else:
                patch = (self._git(*args, "--cached", "--", *paths) or "") + (
                    self._git(*args, "--", *paths) or ""
                )
        untracked = [item["path"] for item in files if item["status"] == "??"]
        truncated = len(dirty) > len(files) or len(untracked) > 10
        for path in untracked[:10]:
            if len(patch) >= MAX_DIFF_BYTES:
                truncated = True
                break
            target = self.cwd / path
            try:
                target.resolve().relative_to(self.cwd.resolve())
                if target.is_symlink() or not target.is_file():
                    continue
                with target.open("rb") as stream:
                    raw = stream.read(MAX_DIFF_BYTES + 1)
            except (OSError, ValueError):
                continue
            truncated |= len(raw) > MAX_DIFF_BYTES
            name = path.replace("\n", r"\n").replace("\r", r"\r")
            patch += f"diff --git a/{name} b/{name}\n"
            if b"\0" in raw:
                patch += "Binary file\n"
            elif raw:
                lines = raw.decode("utf-8", errors="replace").removesuffix("\n").split("\n")
                patch += f"--- /dev/null\n+++ b/{name}\n@@ -0,0 +1,{len(lines)} @@\n"
                patch += "".join(f"+{line}\n" for line in lines)
        created, modified = self._session_paths()
        view = view or self._ledger_view()
        delivery = self._delivery(view) or {}
        verified = list(delivery.get("verified_paths") or [])
        attributed = list(delivery.get("attributed_paths") or [])
        baseline: list[dict[str, str]] = []
        for item in files:
            item["origin"] = self._origin(item["path"], created, modified)
            if item["origin"] == "baseline":
                baseline.append(item)
            if self._covers(item["path"], verified):
                item["verification"] = "verified"
            elif item["origin"] != "baseline" or self._covers(item["path"], attributed):
                item["verification"] = "attributed"
            else:
                item["verification"] = "unverified"
        # A finalized turn commits its files, so the worktree is clean and the
        # loop above finds nothing.  The panel answers "what did this turn
        # change", so fall back to the delivery commit for the paths the
        # delivery record names -- never a blanket ``git show`` of whatever
        # else that commit happened to contain.
        commit = str(delivery.get("commit") or "")
        committed = [
            path
            for path in (verified + attributed)
            if not any(self._covers(item["path"], [path]) for item in files)
        ]
        if commit and committed:
            names = (
                self._git(
                    "--literal-pathspecs",
                    "show",
                    "--relative",
                    "--no-textconv",
                    "--name-status",
                    "-z",
                    "--format=",
                    "--no-color",
                    "--no-ext-diff",
                    "--no-renames",
                    commit,
                    "--",
                    *committed,
                )
                or ""
            )
            entries = iter(names.split("\0"))
            for code in entries:
                path = next(entries, "")
                if not code or not path:
                    continue
                status = code[0].upper()
                files.append(
                    {
                        "status": status,
                        "path": path,
                        "origin": "created" if status == "A" else "modified",
                        "verification": (
                            "verified"
                            if self._covers(path, verified)
                            else "attributed"
                        ),
                    }
                )
            committed_patch = (
                self._git(
                    "--literal-pathspecs",
                    "show",
                    "--relative",
                    "--no-textconv",
                    "--no-color",
                    "--no-ext-diff",
                    "--format=",
                    "--no-renames",
                    commit,
                    "--",
                    *committed,
                )
                or ""
            )
            if committed_patch:
                patch = f"{patch}\n{committed_patch}" if patch else committed_patch
        return {
            "files": files,
            "diff": patch[:MAX_DIFF_BYTES],
            "truncated": truncated or len(patch) > MAX_DIFF_BYTES,
            "baseline": baseline,
            "baseline_count": len(baseline),
            "delivery": delivery or None,
            "ledger": str(view.path) if view.path else None,
        }

    def ledger_events(
        self,
        *,
        kinds: list[str] | None = None,
        limit: int = 200,
        fold: bool = False,
        group: str = "",
    ) -> dict[str, Any]:
        ledger = self._open_ledger()
        if ledger is None:
            return {"events": [], "chain": None, "error": "没有可读的账本"}
        wanted = {str(k) for k in kinds or [] if str(k)}
        limit = max(1, min(int(limit or 200), MAX_LEDGER_EVENTS))
        selected: deque[Any] = deque(maxlen=limit)
        total = 0
        for event in ledger.read():
            kind = str(getattr(event.kind, "value", event.kind))
            if wanted and kind not in wanted:
                continue
            total += 1
            selected.append((event, kind))
        window = [
            {
                "seq": int(event.seq),
                "kind": kind,
                "step_id": str(getattr(event, "step_id", "") or ""),
                "ts": str(getattr(event, "ts", "") or ""),
                "source": str(getattr(event, "source", "") or ""),
                "hash": str(getattr(event, "hash", "") or ""),
                "payload": _jsonable(event.payload),
            }
            for event, kind in selected
        ]
        hidden: dict[str, int] = {}
        shown: list[dict[str, Any]] = window
        if fold:
            shown, hidden = _fold_bookkeeping(window)
        payload: dict[str, Any] = {
            "events": shown,
            "total": total,
            "shown": len(shown),
            "folded": sum(hidden.values()),
            "hidden_by_kind": hidden,
            "chain": self._chain_report(ledger),
            "ledger": str(ledger.path),
        }
        if str(group or "") == "step":
            visible_seqs = {row["seq"] for row in shown} if fold else None
            steps, loose = _group_by_step(window, self.cwd, visible_seqs=visible_seqs)
            loose = _collapse_reads(loose)
            payload["steps"] = steps
            payload["loose"] = loose
        return payload

    def _chain_report(self, ledger: Any) -> dict[str, Any]:
        try:
            report = ledger.verify()
        except Exception as exc:  # noqa: BLE001
            return {"valid": False, "reason": f"{type(exc).__name__}: {exc}"}
        return {
            "valid": bool(getattr(report, "valid", False)),
            "reason": str(getattr(report, "reason", "") or ""),
            "events": int(getattr(report, "events", 0) or 0),
            "last_seq": int(getattr(report, "last_seq", 0) or 0),
            "last_hash": str(getattr(report, "last_hash", "") or ""),
            "truncated_tail": bool(getattr(report, "truncated_tail", False)),
        }

    def evidence_chain(self) -> dict[str, Any]:
        """fact → verdict → claim → delivery, taken from the ledger alone."""

        current = self._ledger_view()
        view = current.evidence()
        if current.chain is None:
            return {
                "facts": [],
                "verdicts": [],
                "claims": [],
                "delivered": None,
                "status": view["status"],
                "projection": {},
                "chain": None,
                "error": "没有可读的账本",
            }
        from xenon.ledger.projections import delivery_record, project

        events = current.events
        groups: dict[str, list[dict[str, Any]]] = {"facts": [], "verdicts": [], "claims": []}
        delivered = None
        for event in events:
            kind = event.kind.value
            group = _EVIDENCE_GROUP.get(kind)
            if group:
                groups[group].append({"seq": event.seq, "payload": _jsonable(event.payload)})
            elif kind == "delivered":
                delivered = {"seq": event.seq, "payload": _jsonable(event.payload)}
        try:
            evidence = project("evidence", events)
        except Exception:  # noqa: BLE001
            evidence = {}
        return {
            **groups,
            "delivered": delivered if delivery_record(events) else None,
            "status": view["status"],
            **({"error": view["error"]} if "error" in view else {}),
            "projection": _jsonable(evidence),
            "chain": current.chain,
            "ledger": str(current.path),
        }

    def plan(self) -> dict[str, Any]:
        """Read plan, phase and operator decision from one verified prefix."""
        ledger = self._open_ledger()
        path = str(ledger.path) if ledger else None
        try:
            from xenon.ledger.projections import (
                delivery_record,
                latest_run_events,
                project_plan,
                project_task_state,
            )
            from xenon.repl.kernel_evidence import decision_for_history

            if ledger is None:
                raise ValueError("没有可读的账本")
            integrity = ledger.verify()
            if not integrity.valid:
                raise ValueError(integrity.reason or "账本校验失败")
            history = ledger.read()
            events = latest_run_events(history)
            projection = project_plan(events)
            decision = decision_for_history(self.repl, history, ledger.task_id)
            phase = project_task_state(events)["phase"]
        except Exception as exc:  # noqa: BLE001 — do not display consent on a broken chain
            return {
                "plan": None,
                "steps": {},
                "accepted": False,
                "proposed": False,
                "rejected": False,
                "current": None,
                "ledger": path,
                "error": f"{type(exc).__name__}: {exc}",
            }
        has_plan = any(event.kind.value == "plan_proposed" for event in events)
        delivered = bool(delivery_record(events))

        accepted = False
        proposed = False
        rejected = False
        status = str((decision or {}).get("status") or "")
        finished_phases = {
            "finalized",
            "delivered",
        }
        if status == "approved":
            accepted = True
        elif status == "rejected":
            rejected = True
        elif has_plan:
            # No user decision: a delivered/finished run executed its plan on
            # its own; anything else with a plan is still waiting for consent.
            if delivered or phase in finished_phases:
                accepted = True
            elif phase not in {"failed", "blocked", "aborted"}:
                proposed = True

        current = None
        steps = projection.get("steps") if isinstance(projection, Mapping) else None
        if isinstance(steps, Mapping):
            for step_id, item in steps.items():
                if isinstance(item, Mapping) and item.get("status") == "running":
                    current = str(step_id)
                    break
        return {
            "plan": _jsonable(projection),
            "accepted": accepted,
            "proposed": proposed,
            "rejected": rejected,
            "current": current,
            "ledger": str(ledger.path),
        }

    def memory(self) -> dict[str, Any]:
        service = None
        getter = getattr(self.repl, "_get_memory_service", None)
        if callable(getter):
            try:
                service = getter()
            except Exception:  # noqa: BLE001 — memory is optional
                service = None
        items: list[dict[str, Any]] = []
        if service is not None:
            try:
                for memory in service.list_all()[:MAX_MEMORIES]:
                    items.append(_jsonable(memory))
            except Exception:  # noqa: BLE001
                items = []
        return {"items": items, "count": len(items)}

    def mcp(self) -> dict[str, Any]:
        # The registry exposes its servers as ``clients`` (name -> MCPClient)
        # plus ``get_pending_server_names()`` for the lazy ones.  The old code
        # probed for ``list_servers``/``servers``, which this class has never
        # had, so ``servers`` was always empty and the panel showed "0 servers"
        # even with several registered.
        servers: list[dict[str, Any]] = []
        tools: list[str] = []
        registry = getattr(self.repl, "_mcp_registry", None)
        if registry is not None:
            clients = getattr(registry, "clients", None)
            if isinstance(clients, Mapping):
                for name, client in clients.items():
                    info = getattr(client, "server_info", None)
                    if not isinstance(info, Mapping):
                        info = {}
                    status: dict[str, Any] = {}
                    describe = getattr(client, "transport_status", None)
                    if callable(describe):
                        try:
                            status = dict(describe() or {})
                        except Exception:  # noqa: BLE001 — status is optional
                            status = {}
                    servers.append(
                        {
                            "name": str(name),
                            "server_name": str(info.get("name") or ""),
                            "version": str(info.get("version") or ""),
                            "connected": bool(status.get("connected", False)),
                            "transport": str(status.get("transport") or ""),
                            "tools": int(len(getattr(client, "tools", None) or [])),
                        }
                    )
            pending = getattr(registry, "get_pending_server_names", None)
            if callable(pending):
                try:
                    for name in pending():
                        servers.append({"name": str(name), "pending": True})
                except Exception:  # noqa: BLE001 — a panel fact, never a crash
                    pass
            tool_map = getattr(registry, "tool_map", None)
            if isinstance(tool_map, Mapping):
                tools = sorted(str(name) for name in tool_map)
        return {"servers": servers, "tools": tools}

    def report(self) -> dict[str, Any]:
        payload = None
        builder = getattr(self.host, "_report_payload", None)
        if callable(builder):
            try:
                payload = builder()
            except Exception:  # noqa: BLE001
                payload = None
        # "还没有模型调用" is an empty state, not a failure: the panel renders
        # an empty report, not a red error, so it must not ride on ``error``.
        return payload or {"models": [], "totals": None}

    def sessions(self) -> dict[str, Any]:
        from xenon.repl.session import resume_sessions

        try:
            rows = resume_sessions()
        except Exception as exc:  # noqa: BLE001
            return {"sessions": [], "error": str(exc)[:500]}
        return {
            "sessions": [
                {
                    "name": str(row.get("name") or ""),
                    "saved_at": str(row.get("saved_at") or ""),
                    "messages": int(row.get("messages") or 0),
                    # 前端反查会话文件靠 path；丢了它，列表就只能显示、
                    # 不能定位到磁盘上的会话。
                    "path": str(row.get("path") or ""),
                }
                for row in rows
            ]
        }

    def sessions_tree(self) -> dict[str, Any]:
        """Fork/rewind tree panel (retired).

        Fork no longer copies an event-log prefix or records a ``fork`` event —
        it switches to a new session id whose history lives in the kernel
        ledger.  The append-only session event logs this panel once read are
        gone (dual-track collapse), so there is no tree to render.
        """

        return {"nodes": [], "roots": []}


def dumps(payload: Mapping[str, Any]) -> str:
    """Debug helper used by tests: stable, UTF-8 JSON."""

    return json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
