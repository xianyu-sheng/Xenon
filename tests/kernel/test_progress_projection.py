"""The pushed progress block: bounded, deterministic, absent when empty.

The point of these tests is not the wording.  It is that a per-turn block can
grow, drift between replays, or quietly become a transcript — each of those
would defeat the reason it was added.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from xenon.kernel.contracts import (
    Budget,
    ModelView,
    StepContract,
    StepKind,
    TaskPhase,
    TaskSpec,
)
from xenon.kernel.view.progress import MAX_CHARS, progress_lines


def _view(**kwargs) -> ModelView:
    task = TaskSpec(task_id="t1", objective="tighten the guard", workspace=".")
    base = ModelView(
        task=task,
        system="sys",
        tools=(),
        working_set=(),
        debt=(),
        budget=Budget(max_steps=40),
        input_seq=7,
        hash="0" * 64,
    )
    return replace(base, **kwargs)


def _steps(count: int) -> tuple[StepContract, ...]:
    return tuple(StepContract(id=index, kind=StepKind.EDIT) for index in range(1, count + 1))


def test_same_view_renders_the_same_bytes() -> None:
    view = _view(
        steps=_steps(3),
        active_step=_steps(3)[1],
        closed_steps=(1,),
        obligations_status=(
            {"id": "o1", "target": "a.py", "met": True},
            {"id": "o2", "target": "b.py", "met": False},
        ),
    )

    assert progress_lines(view) == progress_lines(view)


def test_an_empty_view_pays_nothing() -> None:
    assert progress_lines(_view()) == ()


def test_steps_closed_and_active_are_named() -> None:
    steps = _steps(3)
    view = _view(steps=steps, active_step=steps[1], closed_steps=(1,))

    head = progress_lines(view)[0]

    assert "steps 1/3 closed" in head
    assert "active 2 (edit)" in head


def test_a_closed_active_step_is_not_called_active() -> None:
    steps = _steps(2)
    view = _view(steps=steps, active_step=steps[1], closed_steps=(1, 2))

    head = progress_lines(view)[0]

    assert "steps 2/2 closed" in head
    assert "active" not in head


def test_unproven_obligations_are_named_but_the_list_is_capped() -> None:
    rows = tuple(
        {"id": f"o{index}", "target": f"file{index}.py", "met": False}
        for index in range(10)
    )
    view = _view(obligations_status=rows)

    lines = progress_lines(view, max_items=3)

    assert "obligations 0/10 proven" in lines[0]
    assert "Unproven: file0.py, file1.py, file2.py (+7 more)" in lines[1]


def test_open_debt_is_counted_not_listed() -> None:
    class _Debt:
        pass

    view = _view(debt=(_Debt(), _Debt()))

    assert "2 open debt" in progress_lines(view)[0]


def test_the_block_stays_under_the_character_bound() -> None:
    rows = tuple(
        {"id": f"o{index}", "target": "x" * 60, "met": False} for index in range(30)
    )
    view = _view(steps=_steps(50), obligations_status=rows)

    lines = progress_lines(view)

    assert len("\n".join(lines)) <= MAX_CHARS
    # Whole lines only: a cut-off target reads as a shorter list.
    assert all(line == line.strip() for line in lines)


def test_the_list_is_dropped_rather_than_truncated_when_it_cannot_fit() -> None:
    rows = ({"id": "o1", "target": "y" * 500, "met": False},)
    view = _view(obligations_status=rows)

    lines = progress_lines(view, max_chars=80)

    assert len(lines) == 1
    assert "Unproven" not in lines[0]


def test_it_carries_no_hashes_or_sequence_numbers() -> None:
    view = _view(steps=_steps(2), closed_steps=(1,))

    text = "\n".join(progress_lines(view))

    assert "seq" not in text.lower()
    assert "0" * 16 not in text


@pytest.mark.parametrize("phase", [TaskPhase.RUNNING, TaskPhase.DELIVERING])
def test_the_block_does_not_depend_on_the_phase(phase: TaskPhase) -> None:
    steps = _steps(2)
    running = _view(steps=steps, closed_steps=(1,), phase=TaskPhase.RUNNING)
    other = replace(running, phase=phase)

    assert progress_lines(running) == progress_lines(other)


def test_an_absurd_head_is_clipped_rather_than_emitted_unbounded() -> None:
    """The bound is a contract, not an estimate: a caller can pass any max_chars."""

    steps = _steps(3)
    view = _view(steps=steps, active_step=steps[0], closed_steps=())

    lines = progress_lines(view, max_chars=12)

    assert len(lines) == 1
    assert len(lines[0]) <= 12
    assert lines[0].endswith("…")
