"""Protocol, recovery and independent outcome checks with real tool receipts."""

import json
from dataclasses import replace

import pytest

from evals.basic_tasks import CASES, run_case, scripted
from xenon.harness import llm

# Keep a model-driven task for fault injection even when exact lookups bypass inference.
GENERAL = replace(
    CASES[0], prompt="Inspect settings.txt and give me the release identifier."
)


@pytest.mark.parametrize("case", [GENERAL, CASES[2]])
def test_scripted_lookup(case):
    row = run_case(case)
    assert row["passed"] and row["accepted"]
    assert row["usage"] is None
    assert len(row["tools"]) == 1
    assert row["calls"] == ["planner", "step_actor", "finisher"]
    assert row["evidence"] != "verified"


@pytest.mark.parametrize("wrong_phase", ["step_actor", "finisher"])
def test_lookup_needs_both_source_and_answer(wrong_phase):
    def respond(case, phase):
        if phase == wrong_phase:
            return scripted(CASES[2], phase)
        return scripted(case, phase)

    row = run_case(GENERAL, responder=respond)
    assert row["exact"] != row["observed"]
    assert not row["passed"]


@pytest.mark.parametrize(
    "capability,params",
    [
        ("read", {"file_path": "absent.txt"}),
        ("shell", {"command": "cat settings.txt"}),
    ],
)
def test_recovery_does_not_grant_shell(capability, params):
    first = True

    def respond(case, phase):
        nonlocal first
        if phase == "step_actor" and first:
            first = False
            return json.dumps(
                dict(action="call_tool", capability=capability, params=params)
            )
        return scripted(case, phase)

    row = run_case(GENERAL, responder=respond)
    assert row["passed"] and row["calls"].count("step_actor") == 2
    assert row["tools"] == ([("read", "failed")] if capability == "read" else []) + [
        ("read", "ok")
    ]


def test_lookup_example_does_not_create_write_obligations(monkeypatch):
    seen = []
    build = llm.build_plan_messages

    def capture(view):
        messages = build(view)
        seen.append(messages[-1]["content"])
        return messages

    monkeypatch.setattr(llm, "build_plan_messages", capture)
    assert run_case(GENERAL)["passed"]
    assert llm._READ_ONLY_PLAN in seen[0]
    assert "MUST add an edit step" not in seen[0]
    assert "MUST add an edit step" in llm._PLAN_PROTOCOL
    for protocol in [llm._READ_ONLY_PLAN, llm._PLAN_PROTOCOL]:
        example, _ = json.JSONDecoder().raw_decode(protocol[protocol.index("{") :])
        assert example["steps"][0]["expects"] == []


def test_search_requires_the_observed_line_and_path(tmp_path):
    from evals.basic_tasks import observed

    hit = {"file": "settings.txt", "content": "release_id=cedar-7139"}
    receipts = [{"status": "ok", "effects": [{"type": "search", "matches": [hit]}]}]
    assert observed(CASES[0], tmp_path, receipts)
    hit["file"] = "other/settings.txt"
    assert not observed(CASES[0], tmp_path, receipts)
    hit["file"] = "settings.txt"
    hit["content"] = "release_id=wrong"
    assert not observed(CASES[0], tmp_path, receipts)


def test_model_failure_is_reported_without_a_false_pass():
    def fail(case, phase):
        raise ValueError("private response")

    row = run_case(GENERAL, responder=fail)
    assert not row["passed"]
    assert row["error"] == "ValueError"
    assert "private response" not in str(row)


def test_an_explanation_is_not_a_value_only_answer():
    def verbose(case, phase):
        if phase == "finisher":
            return json.dumps(
                dict(action="finish", answer=f"The value is {case.expected}", claims=[])
            )
        return scripted(case, phase)

    row = run_case(GENERAL, responder=verbose)
    assert row["observed"] and not row["exact"]
    assert not row["passed"]
