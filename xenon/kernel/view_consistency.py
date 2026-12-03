"""The second gate: check the ledger against itself, not against the world.

Xenon has one verification mode so far, and it looks outward: a claim is
compared with a receipt and with the workspace.  That gate can be *wrong
about the world* — a moved file, a fresh clone, a base that predates the
edit — and its false-positive rate is a property of the environment.

View changes need a different gate.  A correction says "an earlier event is
superseded **in the view**"; the event itself stays as written.  No external
fact can confirm that.  What can be confirmed is internal:

* the target it names exists;
* the target is in the past (an event cannot supersede its own future);
* replaying the same events twice yields the same projection.

The asymmetry is the point, and it should be stated rather than discovered:

    world gate  — sees the world, therefore noisy, therefore strong-looking;
    view gate   — sees only the ledger, therefore never contradicts the
                  world, therefore **cannot** prove the view was right.

So this module reports *problems*, never a verdict on the task, and a clean
result means "self-consistent", not "correct".
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping

__all__ = ["Problem", "check", "render_problems"]

#: A correction naming a seq that is not in the ledger: the projection would
#: silently ignore it, and a later reader cannot tell "ignored" from "never
#: happened".
UNKNOWN_TARGET = "unknown_target"
#: A correction whose target is at or after itself.  A view change is by
#: definition about something already written; anything else is a cycle wait
#: to happen.
FUTURE_TARGET = "future_target"
#: Something that is not a correction carrying ``target_seq``.  The parser
#: rejects this on the way in; the ledger is append-only, not append-only-to-us.
UNEXPECTED_TARGET = "unexpected_target"
#: Replaying the same events twice produced different projections.  Only a
#: stateful consumer can do that, and the consumer is stateful on purpose.
NOT_IDEMPOTENT = "not_idempotent"
#: The projection itself refused the input.  A gate that raises on the very
#: record it is meant to judge is not a gate; say so instead of crashing a
#: report.
NOT_PROJECTABLE = "not_projectable"

_TEXT_LIMIT = 160


def _clip(text: Any) -> str:
    value = " ".join(str(text or "").split())
    return value if len(value) <= _TEXT_LIMIT else value[: _TEXT_LIMIT - 1] + "…"


@dataclass(frozen=True, slots=True)
class Problem:
    code: str
    seq: int
    detail: str

    def __post_init__(self) -> None:
        # The bound belongs to the type, not to each call site: a problem is one
        # line in a report, and a detail that interpolates caller-supplied text
        # (a target_seq, a file name) can otherwise be arbitrarily long.
        object.__setattr__(self, "detail", _clip(self.detail))

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "seq": self.seq, "detail": self.detail}


def _kind(event: Any) -> str:
    return str(getattr(getattr(event, "kind", None), "value", "") or "")


def _payload(event: Any) -> Mapping[str, Any]:
    value = getattr(event, "payload", None)
    return value if isinstance(value, Mapping) else {}



def check(events: Iterable[Any]) -> tuple[Problem, ...]:
    """Internal-consistency problems, in ledger order.  Deterministic."""

    rows = list(events)
    seen: set[int] = set()
    problems: list[Problem] = []
    corrections: list[tuple[int, int]] = []

    for event in rows:
        seq = int(getattr(event, "seq", 0) or 0)
        if seq:
            seen.add(seq)
        if _kind(event) != "user_input":
            continue
        payload = _payload(event)
        kind = str(payload.get("kind") or "")
        raw_target = payload.get("target_seq")
        if kind != "correction":
            if raw_target:
                problems.append(
                    Problem(
                        UNEXPECTED_TARGET,
                        seq,
                        f"{kind or 'input'} carries target_seq={_clip(raw_target)}; only "
                        "a correction may target a past event",
                    )
                )
            continue
        try:
            target = int(raw_target or 0)
        except (TypeError, ValueError):
            problems.append(
                Problem(
                    UNKNOWN_TARGET,
                    seq,
                    f"target_seq is not a number: {_clip(raw_target)!r}",
                )
            )
            continue
        corrections.append((seq, target))

    # Resolve targets in a second pass: a correction may name an event that
    # appears later in the *file* order only if the file is out of order, which
    # the hash chain already forbids — but "the seq exists" is a property of
    # the whole ledger, not of the prefix read so far.
    for seq, target in corrections:
        if target <= 0:
            problems.append(
                Problem(UNKNOWN_TARGET, seq, f"target_seq must be positive, got {target}")
            )
        elif target not in seen:
            # Absence first: "seq 999" in a two-event ledger is a wrong target,
            # not a statement about the future, and naming it "future" sends the
            # reader looking for an ordering bug that is not there.
            problems.append(
                Problem(
                    UNKNOWN_TARGET,
                    seq,
                    f"corrects seq {target}, which is not in this ledger; the "
                    "projection would drop it silently",
                )
            )
        elif target >= seq:
            problems.append(
                Problem(
                    FUTURE_TARGET,
                    seq,
                    f"corrects seq {target}, which is not in the past "
                    f"(this event is seq {seq})",
                )
            )

    problems.extend(_idempotence(rows))
    return tuple(problems)


def _idempotence(rows: list[Any]) -> list[Problem]:
    """Same events twice must yield the same projection.

    ``SteeringState`` is stateful by design (it tracks ``consumed_up_to``), so
    the guarantee is worth asserting rather than assuming: a consumer that
    depends on arrival order is exactly where a replay diverges from the live
    run.
    """

    from xenon.kernel.steering import SteeringState

    try:
        first = SteeringState()
        first.consume(rows)
        second = SteeringState()
        second.consume(rows)
    except (TypeError, ValueError, KeyError) as exc:
        # Malformed input is reported, never raised: the consistency check is
        # the last place that may die on a bad ledger.
        return [Problem(NOT_PROJECTABLE, 0, f"the projection refused these events: {exc}")]

    if first.superseded() != second.superseded():
        return [
            Problem(
                NOT_IDEMPOTENT,
                0,
                "replaying the same events produced a different superseded set",
            )
        ]
    if first.extra_constraints() != second.extra_constraints():
        return [
            Problem(
                NOT_IDEMPOTENT,
                0,
                "replaying the same events produced different constraints",
            )
        ]
    return []


def render_problems(problems: Iterable[Problem]) -> str:
    """One line per problem: code, where, and what it means."""

    return "\n".join(
        f"- {item.code} @seq {item.seq}: {_clip(item.detail)}" for item in problems
    )
