"""The view gate: what it can prove, and what it must not pretend to prove."""

from __future__ import annotations

import json

from xenon.kernel.view_consistency import (
    FUTURE_TARGET,
    NOT_IDEMPOTENT,
    NOT_PROJECTABLE,
    UNEXPECTED_TARGET,
    UNKNOWN_TARGET,
    check,
    render_problems,
)
from xenon.ledger.events import EventKind, EventSource
from xenon.ledger.store import Ledger


def _ledger(name: str = "view") -> Ledger:
    return Ledger.in_memory(name)


def _correction(ledger: Ledger, target: int, *, seq_hint: str = "") -> None:
    ledger.append(
        EventKind.USER_INPUT,
        EventSource.USER,
        {"kind": "correction", "scope": "task", "text": seq_hint or "not that one",
         "target_seq": target},
    )


def test_a_clean_ledger_has_no_view_problems() -> None:
    ledger = _ledger()
    ledger.append(EventKind.TASK_STARTED, EventSource.RUNTIME, {"objective": "o"})
    _correction(ledger, 1)

    assert check(ledger.read()) == ()


def test_a_correction_of_a_missing_event_is_reported() -> None:
    """Silently dropping it is the failure mode: a later reader cannot tell
    "ignored" from "never happened"."""

    ledger = _ledger()
    ledger.append(EventKind.TASK_STARTED, EventSource.RUNTIME, {"objective": "o"})
    _correction(ledger, 999)

    problems = check(ledger.read())

    assert [item.code for item in problems] == [UNKNOWN_TARGET]
    assert problems[0].seq > 0
    assert "999" in problems[0].detail


def test_a_correction_cannot_target_itself_or_the_future() -> None:
    """A view change is about something already written.  Anything else is a
    cycle waiting to happen, and a cycle is how "which version wins" becomes
    undecidable."""

    ledger = _ledger()
    ledger.append(EventKind.TASK_STARTED, EventSource.RUNTIME, {"objective": "o"})
    this_seq = ledger.watermark() + 1
    _correction(ledger, this_seq)

    problems = check(ledger.read())

    assert [item.code for item in problems] == [FUTURE_TARGET]


def test_a_non_correction_carrying_a_target_is_reported() -> None:
    """The parser rejects this; the ledger is append-only, not append-only-to-us."""

    ledger = _ledger()
    ledger.append(EventKind.TASK_STARTED, EventSource.RUNTIME, {"objective": "o"})
    ledger.append(
        EventKind.USER_INPUT,
        EventSource.USER,
        {"kind": "constraint", "scope": "task", "text": "be careful", "target_seq": 1},
    )

    assert [item.code for item in check(ledger.read())] == [UNEXPECTED_TARGET]


def test_replaying_twice_yields_the_same_projection() -> None:
    ledger = _ledger()
    ledger.append(EventKind.TASK_STARTED, EventSource.RUNTIME, {"objective": "o"})
    _correction(ledger, 1)
    _correction(ledger, 1, seq_hint="still not that one")

    assert [item.code for item in check(ledger.read())] == []
    assert check(ledger.read()) == check(ledger.read())


def test_a_stateful_consumer_that_diverges_is_caught(monkeypatch) -> None:
    """The guard exists because ``SteeringState`` is stateful on purpose.

    Without it, a consumer that depends on arrival order would diverge from a
    replay and nobody would notice until an audit disagreed with a run.
    """

    from xenon.kernel import steering

    original = steering.SteeringState.consume
    calls = {"n": 0}

    def drifting(self, events):
        calls["n"] += 1
        original(self, events)
        if calls["n"] == 2:
            self.corrections.clear()
        return 0

    monkeypatch.setattr(steering.SteeringState, "consume", drifting)

    ledger = _ledger()
    ledger.append(EventKind.TASK_STARTED, EventSource.RUNTIME, {"objective": "o"})
    _correction(ledger, 1)

    assert [item.code for item in check(ledger.read())] == [NOT_IDEMPOTENT]


def test_the_report_carries_the_second_gate_separately_from_the_chain(tmp_path) -> None:
    """A view problem must not be reported as a broken chain, or the reader
    will look for a corrupted file that does not exist."""

    from xenon.report import build_report

    ledger = _ledger("view-report")
    ledger.append(EventKind.TASK_STARTED, EventSource.RUNTIME, {"objective": "o"})
    _correction(ledger, 999)
    path = tmp_path / "task-view.jsonl"
    path.write_text(
        "\n".join(json.dumps(item.to_dict()) for item in ledger.read()) + "\n",
        encoding="utf-8",
    )

    report = build_report(path)

    assert report["integrity"]["valid"] is True
    assert report["integrity"]["view"]["valid"] is False
    assert report["integrity"]["view"]["problems"][0]["code"] == UNKNOWN_TARGET


def test_problems_render_one_line_each() -> None:
    ledger = _ledger()
    ledger.append(EventKind.TASK_STARTED, EventSource.RUNTIME, {"objective": "o"})
    _correction(ledger, 999)

    text = render_problems(check(ledger.read()))

    assert text.startswith("- unknown_target @seq ")
    assert "\n" not in text.strip()


def test_the_rendered_report_shows_the_view_gate_next_to_the_chain(tmp_path) -> None:
    """A second gate nobody prints is a second gate nobody reads."""

    from xenon.report import build_report, render_comment, render_markdown

    ledger = _ledger("view-render")
    ledger.append(EventKind.TASK_STARTED, EventSource.RUNTIME, {"objective": "o"})
    _correction(ledger, 999)
    path = tmp_path / "task-render.jsonl"
    path.write_text(
        "\n".join(json.dumps(item.to_dict()) for item in ledger.read()) + "\n",
        encoding="utf-8",
    )

    report = build_report(path)

    assert "视图一致性" in render_comment(report)
    assert "unknown_target" in render_comment(report)
    assert "View consistent" in render_markdown(report)


def test_a_non_numeric_target_is_a_problem_not_a_crash() -> None:
    """The ledger is append-only, not validated on write by us alone."""

    ledger = _ledger()
    ledger.append(EventKind.TASK_STARTED, EventSource.RUNTIME, {"objective": "o"})
    ledger.append(
        EventKind.USER_INPUT,
        EventSource.USER,
        {"kind": "correction", "scope": "task", "text": "x", "target_seq": "one"},
    )

    problems = check(ledger.read())

    assert [item.code for item in problems] == [UNKNOWN_TARGET, NOT_PROJECTABLE]
    assert "not a number" in problems[0].detail


def test_a_zero_target_is_reported() -> None:
    ledger = _ledger()
    ledger.append(EventKind.TASK_STARTED, EventSource.RUNTIME, {"objective": "o"})
    ledger.append(
        EventKind.USER_INPUT,
        EventSource.USER,
        {"kind": "correction", "scope": "task", "text": "x", "target_seq": 0},
    )

    problems = check(ledger.read())

    assert [item.code for item in problems] == [UNKNOWN_TARGET]
    assert "positive" in problems[0].detail


def test_diverging_constraints_are_caught_too(monkeypatch) -> None:
    """Idempotence covers the whole projection, not only the superseded set."""

    from xenon.kernel import steering

    original = steering.SteeringState.consume
    calls = {"n": 0}

    def drifting(self, events):
        calls["n"] += 1
        original(self, events)
        if calls["n"] == 2:
            self.constraints.clear()
        return 0

    monkeypatch.setattr(steering.SteeringState, "consume", drifting)

    ledger = _ledger()
    ledger.append(EventKind.TASK_STARTED, EventSource.RUNTIME, {"objective": "o"})
    ledger.append(
        EventKind.USER_INPUT,
        EventSource.USER,
        {"kind": "constraint", "scope": "task", "text": "be careful"},
    )

    assert [item.code for item in check(ledger.read())] == [NOT_IDEMPOTENT]


def test_detail_is_clipped_so_a_problem_cannot_flood_a_report() -> None:
    ledger = _ledger()
    ledger.append(EventKind.TASK_STARTED, EventSource.RUNTIME, {"objective": "o"})
    ledger.append(
        EventKind.USER_INPUT,
        EventSource.USER,
        {"kind": "constraint", "scope": "task", "text": "x",
         "target_seq": "y" * 400},
    )

    problems = check(ledger.read())

    assert len(problems[0].detail) <= 160
    assert problems[0].detail.endswith("…")
