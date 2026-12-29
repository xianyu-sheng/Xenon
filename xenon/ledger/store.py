"""Append-only JSONL ledger with a hash chain and an anchor.

Design rules (see ``docs/notes/EVENT_SOURCE.md`` and ADR 0001):

* one task, one file, one writer (``LoopRuntime`` owns the only writable handle);
* a receipt is an atomic event, not a prose log line;
* every event carries ``seq``, ``prev_hash`` and a content hash;
* an anchor records a checkpoint so a truncated tail can be detected;
* HMAC is optional and never silently waived.
"""

from __future__ import annotations

import json
import os
import threading
import weakref
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from xenon.kernel.contracts import ToolReceipt
from xenon.ledger.events import (
    Event,
    EventKind,
    EventSource,
    canonical_json,
    receipt_event_payload,
    utc_now,
)

ANCHOR_SUFFIX = ".anchor"
_FileStamp = tuple[int, int, int, int, int] | None


def _stamp(path: Path) -> _FileStamp:
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


class LedgerError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class IntegrityReport:
    valid: bool
    reason: str = ""
    events: int = 0
    last_seq: int = 0
    last_hash: str = ""
    truncated_tail: bool = False
    keyed: bool = False
    key_required: bool = False
    anchor_seq: int = 0
    anchor_hash: str = ""


class Ledger:
    """One append-only ledger file for one task."""

    def __init__(
        self,
        path: Path | str | None,
        task_id: str,
        hmac_key: bytes | None = None,
    ) -> None:
        self.path = Path(path) if path is not None else None
        self.task_id = task_id
        self._hmac_key = hmac_key
        self._events: list[Event] = []
        self._load_error = ""
        self._truncated_tail = False
        # Serialises appends from threads that share this handle (parallel
        # child bookkeeping) and guards the tail-refresh check below.
        self._lock = threading.RLock()
        self._writer_state: tuple[_FileStamp, _FileStamp] | None = None
        if self.path is not None and self.path.exists():
            self._load()

    @classmethod
    def open(
        cls,
        path: Path | str,
        task_id: str = "",
        hmac_key: bytes | None = None,
    ) -> "Ledger":
        ledger = cls(path, task_id, hmac_key)
        if not ledger.task_id and ledger._events:
            ledger.task_id = ledger._events[0].task_id
        return ledger

    @classmethod
    def in_memory(
        cls, task_id: str, hmac_key: bytes | None = None
    ) -> "Ledger":
        return cls(None, task_id, hmac_key)

    # ── write path ─────────────────────────────────────────────────────

    def append(
        self,
        kind: EventKind,
        source: EventSource,
        payload: Mapping[str, Any],
        *,
        step_id: str | None = None,
        ts: str | None = None,
    ) -> Event:
        with self._lock:
            self._refresh_tail_if_moved()
            if self._load_error:
                raise LedgerError(f"ledger is corrupt: {self._load_error}")
            if self._truncated_tail:
                raise LedgerError("ledger has an incomplete tail; recover first")
            if not self.task_id:
                raise LedgerError("task_id is required before appending")
            seq = len(self._events) + 1
            prev_hash = self._events[-1].hash if self._events else ""
            event = Event.create(
                seq=seq,
                task_id=self.task_id,
                kind=kind,
                source=source,
                payload=payload,
                step_id=step_id,
                prev_hash=prev_hash,
                ts=ts,
                hmac_key=self._hmac_key,
            )
            if self.path is not None:
                self._persist(event)
            self._events.append(event)
            return event

    def _disk_state(self) -> tuple[_FileStamp, _FileStamp]:
        assert self.path is not None
        return _stamp(self.path), _stamp(self._anchor_path())

    def _refresh_tail_if_moved(self) -> None:
        """Continue only a verified extension of this writer's snapshot.

        Stamps are invalidation hints for sequential writers, not a file lock.
        A newly opened writer also checks the chain before replacing its anchor.
        Read-only snapshot verification stays independent of this fast path.
        """
        if self.path is None:
            return
        state = self._disk_state()
        if state == self._writer_state:
            return
        if state == (None, None) and not self._events and self._writer_state is None:
            return
        if self._writer_state and self._writer_state[1] and state[1] is None:
            raise LedgerError("ledger anchor disappeared underneath this writer")
        current = Ledger.open(self.path, self.task_id, self._hmac_key)
        report = current.verify()
        if not report.valid:
            raise LedgerError(f"cannot continue an invalid ledger: {report.reason}")
        # Compare the verified chain at our watermark. JSON round trips can
        # turn tuples into lists without changing the recorded event.
        n = self.watermark()
        if n and (
            current.watermark() < n or current._events[n - 1].hash != self.last_hash()
        ):
            raise LedgerError("ledger prefix changed underneath this writer")
        if current._events and report.keyed != bool(self._hmac_key):
            raise LedgerError("cannot change the ledger key mode during append")
        if state != self._disk_state():
            raise LedgerError("ledger moved during reload")
        self._events = current._events
        self._load_error = ""
        self._truncated_tail = False

    def append_receipt(
        self, receipt: ToolReceipt, *, step_id: str | None = None
    ) -> Event:
        return self.append(
            EventKind.TOOL_RECEIPT,
            EventSource.TOOL,
            receipt_event_payload(receipt),
            step_id=step_id or receipt.step_id,
        )

    def append_event(self, event: Event) -> Event:
        """Append an externally built event (replay/import).  Validates the chain."""

        with self._lock:
            self._refresh_tail_if_moved()
            if self._load_error:
                raise LedgerError(f"ledger is corrupt: {self._load_error}")
            if self._truncated_tail:
                raise LedgerError("ledger has an incomplete tail; recover first")
            if event.seq != len(self._events) + 1:
                raise LedgerError(
                    f"expected seq {len(self._events) + 1}, got {event.seq}"
                )
            prev = self._events[-1].hash if self._events else ""
            if event.prev_hash != prev:
                raise LedgerError("event prev_hash does not match the ledger tail")
            if not event.verify_hash():
                raise LedgerError("event hash does not verify")
            if event.task_id != self.task_id:
                raise LedgerError("event task_id does not match the ledger")
            if self.path is not None:
                self._persist(event)
            self._events.append(event)
        return event

    # ── read path ──────────────────────────────────────────────────────

    def read(
        self,
        kind: EventKind | str | None = None,
        up_to_seq: int | None = None,
    ) -> tuple[Event, ...]:
        expected = kind.value if isinstance(kind, EventKind) else kind
        limit = up_to_seq if up_to_seq is not None else len(self._events)
        selected: list[Event] = []
        for event in self._events:
            if event.seq > limit:
                break
            if expected is None or event.kind.value == expected:
                selected.append(event)
        return tuple(selected)

    def verified_snapshot(self) -> tuple[Event, ...]:
        """Read exactly this writer's verified history, without refreshing its tip."""
        with self._lock:
            snapshot = self
            if self.path is not None:
                snapshot = Ledger.open(self.path, self.task_id, self._hmac_key)
            report = snapshot.verify()
            if not report.valid:
                raise LedgerError(f"invalid ledger snapshot: {report.reason}")
            events = snapshot.read()
            # JSON normalizes tuples to lists. Compare the full persisted records,
            # including MACs, rather than accepting a matching stored tip.
            if snapshot is not self and (
                len(events) != len(self._events)
                or any(
                    canonical_json(saved.to_dict()) != canonical_json(local.to_dict())
                    for saved, local in zip(events, self._events, strict=True)
                )
            ):
                raise LedgerError("ledger changed on disk")
            return events

    def watermark(self) -> int:
        return self._events[-1].seq if self._events else 0

    def last_hash(self) -> str:
        return self._events[-1].hash if self._events else ""

    @property
    def truncated_tail(self) -> bool:
        return self._truncated_tail

    @property
    def load_error(self) -> str:
        return self._load_error

    # ── integrity ──────────────────────────────────────────────────────

    def verify(self, hmac_key: bytes | None = None) -> IntegrityReport:
        if self._load_error:
            return IntegrityReport(
                valid=False,
                reason=self._load_error,
                events=len(self._events),
                last_seq=self.watermark(),
                last_hash=self.last_hash(),
            )
        if self._truncated_tail:
            return IntegrityReport(
                valid=False,
                reason="incomplete tail",
                events=len(self._events),
                last_seq=self.watermark(),
                last_hash=self.last_hash(),
                truncated_tail=True,
            )

        key = hmac_key if hmac_key is not None else self._hmac_key
        keyed = any(event.mac for event in self._events)
        previous_hash = ""
        for index, event in enumerate(self._events, start=1):
            if self.task_id and event.task_id != self.task_id:
                return self._invalid(
                    f"task_id mismatch at seq {event.seq}",
                    keyed=keyed,
                    key_required=bool(keyed and not key),
                )
            if event.seq != index:
                return self._invalid(
                    f"seq gap at {index}: found {event.seq}",
                    keyed=keyed,
                    key_required=bool(keyed and not key),
                )
            if event.prev_hash != previous_hash:
                return self._invalid(
                    f"prev_hash mismatch at seq {event.seq}",
                    keyed=keyed,
                    key_required=bool(keyed and not key),
                )
            if not event.verify_hash():
                return self._invalid(
                    f"hash mismatch at seq {event.seq}",
                    keyed=keyed,
                    key_required=bool(keyed and not key),
                )
            if keyed:
                if not key:
                    return self._invalid(
                        "hmac key required",
                        keyed=True,
                        key_required=True,
                    )
                if not event.mac or not event.verify_mac(key):
                    return self._invalid(
                        f"hmac mismatch at seq {event.seq}",
                        keyed=True,
                    )
            previous_hash = event.hash

        anchor = self._read_anchor()
        if anchor is not None:
            try:
                anchor_seq = int(anchor.get("seq") or 0)
            except (TypeError, ValueError):
                return self._invalid("anchor seq is invalid")
            anchor_hash = str(anchor.get("hash") or "")
            if anchor_seq < 0 or anchor_hash == "__broken__":
                return self._invalid(
                    "anchor is unreadable",
                    keyed=keyed,
                    anchor_seq=anchor_seq,
                    anchor_hash=anchor_hash,
                )
            if anchor_seq > len(self._events):
                return self._invalid(
                    "ledger is shorter than its anchor (truncated?)",
                    keyed=keyed,
                    anchor_seq=anchor_seq,
                    anchor_hash=anchor_hash,
                )
            if anchor_seq > 0:
                anchored = self._events[anchor_seq - 1]
                if anchored.hash != anchor_hash:
                    return self._invalid(
                        "anchor hash mismatch",
                        keyed=keyed,
                        anchor_seq=anchor_seq,
                        anchor_hash=anchor_hash,
                    )
            if anchor.get("task_id") not in (None, "", self.task_id):
                return self._invalid(
                    "anchor task_id mismatch",
                    keyed=keyed,
                    anchor_seq=anchor_seq,
                    anchor_hash=anchor_hash,
                )

        return IntegrityReport(
            valid=True,
            events=len(self._events),
            last_seq=self.watermark(),
            last_hash=self.last_hash(),
            keyed=keyed,
            anchor_seq=int((anchor or {}).get("seq") or 0),
            anchor_hash=str((anchor or {}).get("hash") or ""),
        )

    def _invalid(self, reason: str, **extra: Any) -> IntegrityReport:
        return IntegrityReport(
            valid=False,
            reason=reason,
            events=len(self._events),
            last_seq=self.watermark(),
            last_hash=self.last_hash(),
            **extra,
        )

    # ── projections ────────────────────────────────────────────────────

    def project(
        self,
        name: str,
        up_to_seq: int | None = None,
        *,
        verify: bool = True,
    ) -> dict[str, Any]:
        from xenon.ledger.projections import project

        if verify:
            report = self.verify()
            if not report.valid:
                raise LedgerError(
                    f"cannot project from an invalid ledger: {report.reason}"
                )
        return project(name, self.read(up_to_seq=up_to_seq))

    def projection_hash(
        self,
        name: str,
        up_to_seq: int | None = None,
        *,
        verify: bool = True,
    ) -> str:
        import hashlib

        payload = canonical_json(
            self.project(name, up_to_seq=up_to_seq, verify=verify)
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    # ── recovery ───────────────────────────────────────────────────────

    def recover_truncated(self) -> Path | None:
        """Move an incomplete tail aside and reopen the last complete prefix."""

        if self.path is None or not self._truncated_tail:
            return None
        raw = self.path.read_bytes()
        last_newline = raw.rfind(b"\n")
        tail = raw[last_newline + 1 :]
        if not tail:
            self._truncated_tail = False
            return None
        stamp = utc_now().replace(":", "").replace(".", "")
        corrupt = self.path.with_name(f"{self.path.name}.corrupt-{stamp}")
        corrupt.write_bytes(tail)
        self.path.write_bytes(raw[: last_newline + 1])
        self._events = []
        self._load_error = ""
        self._truncated_tail = False
        self._load()
        self._writer_state = None
        return corrupt

    # ── persistence ────────────────────────────────────────────────────

    def _load(self) -> None:
        assert self.path is not None
        raw = self.path.read_bytes()
        if not raw:
            return
        lines = raw.split(b"\n")
        complete = raw.endswith(b"\n")
        for index, line in enumerate(lines, start=1):
            if not line:
                if index != len(lines):
                    self._load_error = f"line {index}: blank line"
                    break
                continue
            is_last = index == len(lines)
            if is_last and not complete:
                self._truncated_tail = True
                break
            try:
                data = json.loads(line.decode("utf-8"))
                event = Event.from_dict(data)
            except Exception as exc:  # noqa: BLE001 — report, never hide
                self._load_error = f"line {index}: {exc}"
                break
            self._events.append(event)

    def _persist(self, event: Event) -> None:
        """Remember file identities only after the durable append."""

        assert self.path is not None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        line = (canonical_json(event.to_dict()) + "\n").encode("utf-8")
        with self.path.open("ab") as handle:
            handle.write(line)
            handle.flush()
            os.fsync(handle.fileno())
        self._write_anchor_best_effort(event)
        self._writer_state = self._disk_state()

    def _write_anchor_best_effort(self, event: Event) -> None:
        """An anchor failure must not lose a durable event; verify can catch up."""

        try:
            self._write_anchor(event)
        except OSError:
            return

    def _write_anchor(self, event: Event) -> None:
        assert self.path is not None
        anchor = {
            "task_id": self.task_id,
            "seq": event.seq,
            "hash": event.hash,
            "updated_at": utc_now(),
        }
        target = self._anchor_path()
        temp = target.with_name(target.name + ".tmp")
        temp.write_text(canonical_json(anchor), encoding="utf-8")
        os.replace(temp, target)

    def _anchor_path(self) -> Path:
        assert self.path is not None
        path = self.path.with_name(self.path.name + ANCHOR_SUFFIX)
        if os.name != "nt":
            return path
        # Windows can open the JSONL while the longer .anchor.tmp name
        # exceeds MAX_PATH. Use the same spelling for reads, stamps and replace.
        absolute = os.path.abspath(path)
        if len((absolute + ".tmp").encode("utf-16-le", "surrogatepass")) < 2 * 260:
            return path
        if absolute.startswith(("\\\\?\\", "\\\\.\\")):
            return path
        if absolute.startswith("\\\\"):
            return Path("\\\\?\\UNC\\" + absolute[2:])
        return Path("\\\\?\\" + absolute)

    def _read_anchor(self) -> Mapping[str, Any] | None:
        if self.path is None:
            return None
        anchor = self._anchor_path()
        if not anchor.exists():
            return None
        try:
            data = json.loads(anchor.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 — a broken anchor is invalid, not absent
            return {"seq": -1, "hash": "__broken__"}
        if not isinstance(data, dict):
            return {"seq": -1, "hash": "__broken__"}
        return data


class ReadOnlyLedger:
    """Read-only view for projections.  Writing is a type error at runtime."""

    def __init__(self, ledger: Ledger) -> None:
        self._ledger = ledger

    def read(
        self,
        kind: EventKind | str | None = None,
        up_to_seq: int | None = None,
    ) -> tuple[Event, ...]:
        return self._ledger.read(kind=kind, up_to_seq=up_to_seq)

    def watermark(self) -> int:
        return self._ledger.watermark()

    def verify(self, hmac_key: bytes | None = None) -> IntegrityReport:
        return self._ledger.verify(hmac_key=hmac_key)

    def project(
        self,
        name: str,
        up_to_seq: int | None = None,
        *,
        verify: bool = True,
    ) -> dict[str, Any]:
        return self._ledger.project(name, up_to_seq=up_to_seq, verify=verify)

    def projection_hash(
        self,
        name: str,
        up_to_seq: int | None = None,
        *,
        verify: bool = True,
    ) -> str:
        return self._ledger.projection_hash(
            name, up_to_seq=up_to_seq, verify=verify
        )

    def append(self, *_args: Any, **_kwargs: Any) -> None:
        raise TypeError("read-only ledger view cannot append")


def read_events(
    path: Path | str,
    *,
    task_id: str = "",
    hmac_key: bytes | None = None,
    verify: bool = True,
) -> Sequence[Event]:
    ledger = Ledger.open(path, task_id=task_id, hmac_key=hmac_key)
    if verify:
        report = ledger.verify()
        if not report.valid:
            raise LedgerError(f"cannot read an invalid ledger: {report.reason}")
    return ledger.read()


_SHARED_LEDGERS: "weakref.WeakValueDictionary[str, Ledger]" = (
    weakref.WeakValueDictionary()
)
_SHARED_LOCK = threading.RLock()


def open_shared(
    path: Path | str,
    task_id: str = "",
    hmac_key: bytes | None = None,
) -> Ledger:
    """One ``Ledger`` object per file, per process.

    The design rule is one writer per task, but the parent process and the
    runtime it hosts are two callers: child lifecycle records are written
    through a second handle, and two handles cache independently, so both
    compute the same ``seq`` and a divergent ``prev_hash``.  Sharing the
    instance keeps the chain linear without threading an object through every
    caller.

    A mismatched ``task_id`` is a programming error, not something to paper
    over: two tasks must never write one file.
    """

    key = os.path.normcase(os.path.abspath(str(path)))
    with _SHARED_LOCK:
        existing = _SHARED_LEDGERS.get(key)
        if existing is not None:
            if existing._hmac_key != hmac_key:
                raise LedgerError("shared ledger key context differs")
            if task_id and existing.task_id and existing.task_id != task_id:
                raise LedgerError(
                    f"ledger {path} belongs to task {existing.task_id!r}, "
                    f"not {task_id!r}"
                )
            if task_id and not existing.task_id:
                existing.task_id = task_id
            return existing
        ledger = Ledger.open(path, task_id, hmac_key)
        _SHARED_LEDGERS[key] = ledger
        return ledger
