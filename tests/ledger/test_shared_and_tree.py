"""Shared writer and branch seals (design doc §7 / ledger ADR).

Two properties are pinned here:

* one file, one in-process ``Ledger`` object — two cached handles would compute
  the same ``seq`` and a divergent ``prev_hash``;
* a child chain is a *side chain* the parent seals by reference, so verifying
  the parent also verifies the branch and a tamper is reported as a fact.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import xenon.kernel  # noqa: F401 — ledger<->kernel import cycle
from xenon.ledger.events import EventKind, EventSource
from xenon.ledger.store import Ledger, LedgerError, open_shared
from xenon.ledger.tree import verify_tree


def _append(ledger: Ledger, kind: EventKind = EventKind.STATE_TRANSITION) -> None:
    ledger.append(kind, EventSource.RUNTIME, {"note": "x"})


def test_one_file_gets_one_ledger_object(tmp_path: Path) -> None:
    path = tmp_path / "l.jsonl"

    first = open_shared(path, "t1")
    second = open_shared(path, "t1")

    assert first is second


def test_a_second_handle_cannot_fork_the_chain(tmp_path: Path) -> None:
    """Simulates another writer: the first handle must notice and continue."""

    path = tmp_path / "l.jsonl"
    mine = open_shared(path, "t1")
    _append(mine)

    other = Ledger(path, "t1")  # a separate cached chain, like a second process
    _append(other)

    _append(mine)  # must reload first, or it would reuse seq 2 / the old tail

    reader = Ledger.open(path, "t1")
    assert reader.verify().valid
    assert [event.seq for event in reader.read()] == [1, 2, 3]


@pytest.mark.parametrize(
    "change", ["deleted", "shorter", "same_size", "longer", "anchor"]
)
def test_changed_storage_cannot_reuse_a_stale_tail(tmp_path: Path, change: str) -> None:
    path = tmp_path / "task.jsonl"
    anchor = tmp_path / "task.jsonl.anchor"
    writer = open_shared(path, "t1")
    _append(writer)
    if change == "deleted":
        path.unlink()
    elif change == "shorter":
        path.write_bytes(b"")
    elif change == "anchor":
        anchor.write_text("[]", encoding="utf-8")
    else:
        # Even an internally valid replacement with its own matching anchor
        # must share the writer's previous prefix.
        other = Ledger(tmp_path / "other", "t1")
        other.append(EventKind.STATE_TRANSITION, EventSource.RUNTIME, {"note": "y"})
        assert other.path.stat().st_size == path.stat().st_size
        if change == "longer":
            _append(other)
        other.path.replace(path)
        (tmp_path / "other.anchor").replace(anchor)
        assert Ledger.open(path).verify().valid
    before = path.read_bytes() if path.exists() else None
    checkpoint = anchor.read_bytes()
    for _ in range(2):
        with pytest.raises(LedgerError):
            _append(writer)
    assert (path.read_bytes() if path.exists() else None) == before
    assert anchor.read_bytes() == checkpoint
    assert writer.watermark() == 1


def test_reopening_does_not_overwrite_a_conflicting_anchor(tmp_path: Path) -> None:
    path = tmp_path / "task.jsonl"
    _append(Ledger(path, "t1"))
    (tmp_path / "task.jsonl.anchor").write_text('{"seq":2}', encoding="utf-8")
    with pytest.raises(LedgerError):
        _append(Ledger.open(path))
    assert not Ledger.open(path).verify().valid


def test_shared_writer_rejects_another_key_context(tmp_path: Path) -> None:
    path = tmp_path / "task.jsonl"
    writer = open_shared(path, "t1", b"first")
    _append(writer)
    for key in (None, b"other"):
        with pytest.raises(LedgerError):
            open_shared(path, "t1", key)
    assert open_shared(path, "t1", b"first") is writer


def test_verified_growth_preserves_json_equivalent_payloads(tmp_path: Path) -> None:
    path = tmp_path / "task.jsonl"
    writer = open_shared(path, "t1")
    writer.append(EventKind.STATE_TRANSITION, EventSource.RUNTIME, {"steps": (1, 2)})
    _append(Ledger.open(path))
    _append(writer)
    fresh = Ledger.open(path)
    assert fresh.watermark() == 3 and fresh.verify().valid


def test_anchor_loss_requires_an_explicit_reopen(tmp_path: Path) -> None:
    path = tmp_path / "task.jsonl"
    writer = open_shared(path, "t1")
    _append(writer)
    (tmp_path / "task.jsonl.anchor").unlink()
    with pytest.raises(LedgerError):
        _append(writer)
    # A fresh reader retains the documented anchor-optional behavior.
    assert Ledger.open(path).verify().valid


def test_imported_event_cannot_switch_an_existing_ledger_to_keyed(tmp_path: Path) -> None:
    path = tmp_path / "task.jsonl"
    source = Ledger.in_memory("t1")
    _append(source)
    Ledger(path, "t1").append_event(source.read()[0])
    with pytest.raises(LedgerError, match="key mode"):
        _append(Ledger.open(path, hmac_key=b"other"))
    assert Ledger.open(path).verify().valid
    assert Ledger.open(path).watermark() == 1


def test_another_append_during_reload_requires_a_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "task.jsonl"
    writer = Ledger(path, "t1")
    _append(writer)
    other = Ledger.open(path)
    _append(other)
    original = writer._disk_state
    checks = 0

    def observe():
        nonlocal checks
        checks += 1
        if checks == 2:
            _append(other)
        return original()

    monkeypatch.setattr(writer, "_disk_state", observe)
    with pytest.raises(LedgerError, match="moved during reload"):
        _append(writer)
    assert writer.watermark() == 1
    _append(writer)
    fresh = Ledger.open(path)
    assert fresh.watermark() == 4 and fresh.verify().valid


def _child(path: Path, parent_task_id: str) -> Ledger:
    child = Ledger(path, "child-1")
    child.append(
        EventKind.TASK_STARTED,
        EventSource.RUNTIME,
        {"parent_task_id": parent_task_id, "objective": "x"},
    )
    child.append(EventKind.FINALIZED, EventSource.RUNTIME, {"evidence_status": "verified"})
    return child


def _sealed_parent(tmp_path: Path) -> tuple[Path, Ledger]:
    parent_path = tmp_path / "parent.jsonl"
    parent = Ledger(parent_path, "t1")
    _append(parent)
    base_seq, base_hash = parent.watermark(), parent.last_hash()

    child = _child(tmp_path / "child-1.jsonl", "t1")
    parent.append(
        EventKind.CHILD_STARTED,
        EventSource.RUNTIME,
        {
            "child_id": "child-1",
            "objective": "x",
            "branch": {
                "task_id": "child-1",
                "ledger": "child-1.jsonl",
                "base_seq": base_seq,
                "base_hash": base_hash,
                "depth": 1,
            },
        },
    )
    parent.append(
        EventKind.CHILD_FINISHED,
        EventSource.RUNTIME,
        {
            "child_id": "child-1",
            "branch": {
                "task_id": "child-1",
                "ledger": "child-1.jsonl",
                "head_seq": child.watermark(),
                "head_hash": child.last_hash(),
                "event_count": len(child.read()),
                "sealed": True,
            },
        },
    )
    return parent_path, child


def test_a_sealed_branch_verifies(tmp_path: Path) -> None:
    parent_path, _child_ledger = _sealed_parent(tmp_path)

    integrity, reports = verify_tree(parent_path)

    assert integrity.valid
    assert [report.state for report in reports] == ["sealed"]


def test_a_tampered_child_chain_is_reported(tmp_path: Path) -> None:
    parent_path, child = _sealed_parent(tmp_path)
    # Someone appended to the child after the parent sealed its head.
    child.append(EventKind.DELIVERED, EventSource.RUNTIME, {"answer": "late"})

    integrity, reports = verify_tree(parent_path)

    assert integrity.valid  # the parent chain itself is untouched
    assert reports[0].state == "tampered"
    assert "sealed head" in reports[0].detail


def test_a_missing_child_ledger_is_reported_not_ignored(tmp_path: Path) -> None:
    parent_path, _ = _sealed_parent(tmp_path)
    (tmp_path / "child-1.jsonl").unlink()

    _integrity, reports = verify_tree(parent_path)

    assert reports[0].state == "missing"
