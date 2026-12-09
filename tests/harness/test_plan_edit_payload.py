"""A plan step that promises a file change must carry the edit that makes it.

Root cause (#520, measured): the planner emitted an ``edit`` step whose
``edits`` list was empty but which still declared a ``file_changed``
expectation.  The verifier then reported "no changed file fact" forever --
nothing was ever written under that obligation -- and the run degraded to
PARTIAL with a gap the model could never close.  ``parse_plan`` must reject
that structurally-inconsistent plan up front instead of letting the ghost
obligation reach the ledger.
"""

from __future__ import annotations

import pytest

from xenon.harness.plan import PlanError, parse_plan


def _plan(expects: list[dict], params: dict) -> dict:
    return {
        "objective": "edit a file",
        "steps": [
            {
                "id": 1,
                "kind": "edit",
                "capability": "edit",
                "params": params,
                "expects": expects,
            }
        ],
    }


_CHANGE = [{"id": "e1", "kind": "file_changed", "target": "a.py"}]


def test_edit_with_empty_edits_and_a_change_promise_is_rejected() -> None:
    with pytest.raises(PlanError, match="edit payload is empty"):
        parse_plan(_plan(_CHANGE, {"edits": []}))


def test_edit_with_empty_files_and_a_change_promise_is_rejected() -> None:
    with pytest.raises(PlanError, match="edit payload is empty"):
        parse_plan(_plan(_CHANGE, {"files": []}))


def test_edit_with_only_file_created_promise_is_rejected_too() -> None:
    plan = _plan([{"id": "e1", "kind": "file_created", "target": "b.py"}], {"edits": []})
    with pytest.raises(PlanError, match="edit payload is empty"):
        parse_plan(plan)


def test_edit_with_real_edits_parses() -> None:
    plan = parse_plan(
        _plan(_CHANGE, {"edits": [{"file_path": "a.py", "old_text": "x", "new_text": "y"}]})
    )
    assert plan.proposal.steps[0].expects[0].id == "e1"


def test_edit_with_real_files_parses() -> None:
    plan = parse_plan(
        _plan(_CHANGE, {"files": [{"path": "a.py", "content": "x = 1\n"}]})
    )
    assert plan.proposal.steps[0].expects[0].id == "e1"


def test_edit_without_a_change_promise_needs_no_payload() -> None:
    # An edit step that promises nothing about files is allowed to be empty
    # (e.g. the planner is still deciding); only the *promise* is what forces a
    # payload.
    plan = parse_plan(_plan([], {"edits": []}))
    assert plan.proposal.steps[0].expects == ()


def test_edit_with_absent_payload_defers_to_execution() -> None:
    # A plan-only phase cannot author file content it has not read, so it may
    # omit the payload entirely and let the execution step actor materialise
    # the write.  Only an *explicitly empty* payload contradicts the promise.
    plan = parse_plan(_plan(_CHANGE, {}))
    assert plan.proposal.steps[0].expects[0].id == "e1"


def test_edit_promising_only_a_test_still_needs_no_payload() -> None:
    plan = parse_plan(
        _plan([{"id": "t1", "kind": "test_passed", "target": "tests/test_x.py"}], {})
    )
    assert plan.proposal.steps[0].expects[0].id == "t1"


def test_non_edit_step_is_not_checked() -> None:
    plan = parse_plan(
        {
            "objective": "verify",
            "steps": [
                {
                    "id": 1,
                    "kind": "verify",
                    "capability": "verify",
                    "params": {"command": "pytest"},
                    "expects": [{"id": "t1", "kind": "test_passed", "target": "x"}],
                }
            ],
        }
    )
    assert plan.proposal.steps[0].kind.value == "verify"
