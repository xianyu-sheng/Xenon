"""Identify historical test claims settled by a fresh, verified plan round."""

from __future__ import annotations

from collections import defaultdict
from typing import Sequence

from xenon.kernel.contracts import Claim, PropositionKind, ResolutionStatus
from xenon.kernel.controller import ClaimResolver, facts_from_events
from xenon.ledger.events import Event, EventKind, EventSource


def recovered_tests(events: Sequence[Event]) -> dict[int, int]:
    """Map unresolved resolution sequences to proposal indices in one run.

    Never rewrite the original resolution. Require one identical proposal per
    participating round, ordered one-to-one resolutions and fresh evidence in
    the final round. A reused id on its own has no evidentiary value.
    """
    rounds = [0]
    proposed: dict[str, list[tuple[int, int, Event]]] = defaultdict(list)
    resolved: dict[str, list[tuple[int, Event]]] = defaultdict(list)
    count = 0
    for event in events:
        if (event.kind is EventKind.CONTROL_DECISION and event.source is EventSource.GATE
                and event.payload.get("decision") == "start_next_plan_round"):
            rounds.append(event.seq)
        elif event.kind is EventKind.CLAIM_PROPOSED:
            key = str(event.payload.get("claim_id") or event.payload.get("id") or "")
            proposed[key].append((rounds[-1], count, event))
            count += 1
        elif event.kind is EventKind.CLAIM_RESOLVED:
            key = str(event.payload.get("claim_id") or event.payload.get("id") or "")
            resolved[key].append((rounds[-1], event))

    recovered = {}
    if len(rounds) == 1:
        return recovered
    facts = None
    for key, rows in proposed.items():
        results = resolved[key]
        if not key or len(rows) < 2 or len(rows) != len(results):
            continue
        start, _, last = rows[-1]
        payload = last.payload
        if (start != rounds[-1] or payload.get("kind") != "test_passed"
                or not payload.get("target") or len({r for r, _, _ in rows}) != len(rows)):
            continue
        if any(
            r != rr or proposal.seq >= resolution.seq or proposal.payload != payload
            or resolution.source is not EventSource.GATE
            for (r, _, proposal), (rr, resolution) in zip(rows, results, strict=True)
        ):
            continue
        final = results[-1][1]
        if final.payload.get("status") != "bound" or any(
            e.payload.get("status") != "unresolved" or e.payload.get("fact_ids")
            for _, e in results[:-1]
        ):
            continue
        try:
            claim = Claim(
                id=key, kind=PropositionKind.TEST_PASSED, target=str(payload["target"]),
                expect=dict(payload.get("expect") or {}),
                since_seq=max(start, int(payload.get("since_seq") or 0)),
            )
            if facts is None:
                facts = facts_from_events(events)
            expected = tuple(final.payload.get("fact_ids") or ())
            # Check the recorded binding at the time and again at delivery.
            resolver = ClaimResolver()
            before = tuple(f for f in facts if f.seq < final.seq)
            for snapshot in (before, facts):
                binding = resolver.resolve_facts(claim, snapshot)
                if (binding.status is not ResolutionStatus.BOUND or not expected
                        or binding.fact_ids != expected):
                    break
            else:
                for (_, index, _), (_, event) in zip(rows[:-1], results[:-1], strict=True):
                    recovered[event.seq] = index
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    return recovered
