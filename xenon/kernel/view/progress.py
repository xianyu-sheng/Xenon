"""A bounded "where am I" block for the turn tail.

Why this exists: the loop is *state on demand* — the fixed prefix and the
latest event are what a request carries, and everything else waits for the
model to call ``get_state``.  That is cheap and cache-stable, but it assumes
the model knows it should ask.  A measured run passed its test, asked for
state, read ``debt: []``, and then spent five more calls re-running the same
test until the step budget killed it — ``debt`` empty means "nothing
outstanding", not "everything proven".

``obligations_status`` answered that question, but only when asked.  This
module moves a *slice* of it into every turn, at the tail where it cannot
disturb the provider's cached prefix.

Three rules, each with a test:

* **bounded** — a long plan must not turn the tail into a transcript;
* **deterministic** — same view, same bytes, so a replay can compare them;
* **absent when empty** — a task with no plan and no obligations gets nothing.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping, Sequence

__all__ = ["progress_lines"]

#: The whole block, not per line.  A tail that grows with the plan is the
#: transcript this design exists to avoid.
MAX_CHARS = 400
#: How many unproven targets to name before collapsing into "(+N more)".
MAX_ITEMS = 6


def _kind(value: Any) -> str:
    return str(getattr(value, "value", value) or "?")


def _proven(row: Mapping[str, Any]) -> bool:
    return bool(row.get("met"))


def _target(row: Mapping[str, Any]) -> str:
    return str(row.get("target") or row.get("id") or "")


def progress_lines(
    view: Any,
    *,
    max_chars: int = MAX_CHARS,
    max_items: int = MAX_ITEMS,
) -> tuple[str, ...]:
    """Render "steps closed / obligations proven / debts open" for the tail.

    Returns ``()`` when the view has nothing to say — a chat turn with no plan
    and no obligations should not pay for a progress block that would read
    ``steps 0/0``.
    """

    steps: Sequence[Any] = tuple(getattr(view, "steps", ()) or ())
    closed = frozenset(int(item) for item in (getattr(view, "closed_steps", ()) or ()))
    obligations: Sequence[Mapping[str, Any]] = tuple(
        getattr(view, "obligations_status", ()) or ()
    )
    debt: Iterable[Any] = tuple(getattr(view, "debt", ()) or ())

    segments: list[str] = []
    if steps:
        done = sum(1 for step in steps if int(getattr(step, "id", 0)) in closed)
        segment = f"steps {done}/{len(steps)} closed"
        active = getattr(view, "active_step", None)
        if active is not None and int(getattr(active, "id", 0)) not in closed:
            segment += f", active {int(getattr(active, 'id', 0))} ({_kind(getattr(active, 'kind', None))})"
        segments.append(segment)
    if obligations:
        proven = sum(1 for row in obligations if _proven(row))
        segments.append(f"obligations {proven}/{len(obligations)} proven")
    open_debt = len(tuple(debt))
    if open_debt:
        segments.append(f"{open_debt} open debt")
    if not segments:
        return ()

    head = "Progress: " + " · ".join(segments)
    lines = [head]

    unproven = [_target(row) for row in obligations if not _proven(row)]
    unproven = [item for item in unproven if item]
    if unproven:
        shown = unproven[:max_items]
        rest = f" (+{len(unproven) - len(shown)} more)" if len(unproven) > len(shown) else ""
        candidate = "Unproven: " + ", ".join(shown) + rest
        # Only add the line if it fits whole: a truncated target list reads as
        # a shorter list, which is the one thing this block must not imply.
        if len(head) + 1 + len(candidate) <= max_chars:
            lines.append(candidate)

    if len(head) > max_chars:
        # Unreachable with the segments above, but a projection that can emit
        # an unbounded line is a bug waiting for a bigger plan.
        return (head[: max(0, max_chars - 1)] + "…",)
    return tuple(lines)
