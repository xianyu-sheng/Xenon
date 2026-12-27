"""`xenon replay --why` (#456): the ledger answers "why wasn't it delivered?".

The contract under test is the one in the issue:

* conclusion first — delivered or not, and the reason in the ledger's words;
* at most five decisive facts, ranked by what actually decided the run;
* an interrupted call says ``outcome unknown`` instead of guessing;
* a delivered run explains *what makes it count*, not why it stopped;
* pure fold: no model, no workspace, no clock — the same ledger, the same lines.
"""

from __future__ import annotations

import json

from xenon.ledger.events import EventKind, EventSource
from xenon.ledger.store import Ledger
from xenon.replay import render_why, why


def _ledger() -> Ledger:
    return Ledger.in_memory("why-test")


def _append(ledger: Ledger, event: EventKind, **payload) -> None:
    # `kind` is taken: a policy_decision's payload carries its own `kind`.
    ledger.append(event, EventSource.RUNTIME, payload)


def _receipt(ledger: Ledger, *, tool: str, status: str, error: str = "") -> None:
    ledger.append(
        EventKind.TOOL_RECEIPT,
        EventSource.TOOL,
        {
            "receipt": {
                "tool": tool,
                "status": status,
                "error": error,
                "call_id": f"call-{tool}",
            }
        },
    )


def test_a_refused_capability_outranks_the_debt_it_left() -> None:
    ledger = _ledger()
    _append(ledger, EventKind.TASK_STARTED, objective="ship it")
    _append(ledger, EventKind.STEP_STARTED, step_id="1")
    _receipt(ledger, tool="test", status="failed", error="pytest exited 1")
    _append(
        ledger,
        EventKind.DEBT_OPENED,
        obligation_id="e1",
        reason="no passing test receipt",
    )
    _append(
        ledger,
        EventKind.POLICY_DECISION,
        kind="veto",
        reason="shell requires approval",
        scope=["shell"],
    )
    _append(
        ledger,
        EventKind.STATE_TRANSITION,
        **{"from": "verifying", "to": "blocked", "reason": "3 rounds without delivery"},
    )

    data = why(ledger.read())

    assert data["delivered"] is False
    assert data["status"] == "not delivered"
    # The gate's own words beat the state transition: a transition reason can
    # be a bare token, and this one is the sentence a reader can act on.
    assert data["reason"] == "shell requires approval（范围：shell）"
    # The veto decided the run; the failed test and the debt are support.  Rank
    # decides *which* facts survive; the surviving ones read chronologically.
    assert {fact["kind"] for fact in data["facts"]} == {
        "tool_receipt",
        "debt_opened",
        "policy_decision",
    }
    veto = next(f for f in data["facts"] if f["kind"] == "policy_decision")
    assert veto["weight"] == 5
    assert "shell requires approval" in veto["text"]
    assert [fact["seq"] for fact in data["facts"]] == sorted(
        fact["seq"] for fact in data["facts"]
    )


def test_only_five_facts_survive_and_the_rest_are_counted() -> None:
    ledger = _ledger()
    _append(ledger, EventKind.TASK_STARTED, objective="many failures")
    for index in range(9):
        _receipt(ledger, tool=f"tool{index}", status="failed", error=f"boom {index}")

    data = why(ledger.read())

    assert len(data["facts"]) == 5
    assert data["hidden_facts"] == 4
    assert "4 条已省略" in render_why(data)


def test_an_interrupted_call_is_unknown_not_failed() -> None:
    ledger = _ledger()
    _append(ledger, EventKind.TASK_STARTED, objective="interrupt")
    _append(ledger, EventKind.TOOL_INTERRUPTED, tool="bash", call_id="c1")

    data = why(ledger.read())

    text = data["facts"][0]["text"]
    assert "outcome=unknown" in text
    assert "failed" not in text


def test_a_delivered_run_explains_what_makes_it_count() -> None:
    ledger = _ledger()
    _append(ledger, EventKind.TASK_STARTED, objective="edit a.py")
    _append(
        ledger,
        EventKind.DELIVERED,
        answer="done",
        claims=[{"claim_id": "c1", "kind": "file_changed", "target": "a.py"}],
        verdicts=[{"obligation_id": "c1", "status": "satisfied", "stage": "v2"}],
        finalize={"commit": "abc1234", "verified_paths": ["a.py"]},
    )
    _append(ledger, EventKind.FINALIZED, commit="abc1234", evidence_status="verified")

    data = why(ledger.read())
    rendered = render_why(data)

    assert data["delivered"] is True
    assert data["proof"]["satisfied"] == 1
    assert data["proof"]["verified_paths"] == ["a.py"]
    assert "1/1 条声明有回执" in rendered
    assert "a.py" in rendered
    # A delivered run does not need "why it stopped".
    assert "原因" not in rendered


def test_finalization_without_a_delivery_event_says_so() -> None:
    ledger = _ledger()
    _append(ledger, EventKind.FINALIZED, commit=None, evidence_status="unverified")

    rendered = render_why(why(ledger.read()))

    assert "未交付" in rendered
    assert "没有 delivered 事件" in rendered


def test_open_debt_is_reported_by_reason_not_by_id() -> None:
    ledger = _ledger()
    _append(ledger, EventKind.DEBT_OPENED, obligation_id="e1", reason="no test run")
    _append(ledger, EventKind.DEBT_OPENED, obligation_id="e2", reason="file never read")
    _append(ledger, EventKind.DEBT_CLOSED, obligation_id="e2")

    data = why(ledger.read())

    assert data["open_debt"] == ["no test run"]
    assert "no test run" in data["next_step"]


def test_a_question_to_the_user_is_not_a_failed_delivery() -> None:
    ledger = _ledger()
    _append(ledger, EventKind.USER_QUESTION, question="which branch?")

    data = why(ledger.read())

    assert data["reason"] == "等待你的回答：which branch?"


def test_json_payload_is_stable() -> None:
    ledger = _ledger()
    _append(ledger, EventKind.TASK_STARTED, objective="x")
    _receipt(ledger, tool="read", status="failed", error="not found")

    data = why(ledger.read())

    assert set(data) == {
        "events",
        "delivered",
        "status",
        "evidence_status",
        "final_phase",
        "reason",
        "open_debt",
        "facts",
        "proof",
        "code",
        "next_step",
        "hidden_facts",
    }
    # Serializable without a custom encoder: the panel/CI consume this.
    assert json.loads(json.dumps(data, ensure_ascii=False))["facts"][0]["kind"] == (
        "tool_receipt"
    )


def test_a_whole_shell_script_never_becomes_a_fact_line() -> None:
    ledger = _ledger()
    _append(
        ledger,
        EventKind.POLICY_DECISION,
        kind="require_approval",
        reason="shell requires approval",
        scope=["shell", "$c = Get-Content a.txt | Where-Object { $_.Trim() -ne '' }"],
    )

    data = why(ledger.read())

    assert len(data["facts"][0]["text"]) <= 160
    assert data["facts"][0]["text"].count("\n") == 0


def test_the_reason_survives_without_a_workspace() -> None:
    """A replay must answer after the worktree is gone — it never reads one."""

    ledger = _ledger()
    _append(ledger, EventKind.TOOL_INTERRUPTED, tool="bash", call_id="c1")
    events = list(ledger.read())

    assert render_why(why(events)) == render_why(why(events))


def test_a_repeated_veto_does_not_fill_every_slot() -> None:
    """A stalled loop records the same veto each round; five lines should not
    all say the same thing."""

    ledger = _ledger()
    for _ in range(6):
        _append(
            ledger,
            EventKind.POLICY_DECISION,
            kind="veto",
            reason="stalled: 180s without new information",
        )
    _receipt(ledger, tool="bash", status="failed", error="boom")

    data = why(ledger.read())

    texts = [fact["text"] for fact in data["facts"]]
    assert len(texts) == len(set(texts))
    assert len(data["facts"]) == 2


def test_the_cli_flag_prints_the_report_and_exits_zero(tmp_path, capsys, monkeypatch):
    """`xenon replay <ledger> --why` — the flag is the interface the issue asks for."""

    from xenon import main as xenon_main

    ledger = Ledger(tmp_path / "task-1.jsonl", "task-1")
    ledger.append(
        EventKind.TOOL_INTERRUPTED, EventSource.RUNTIME, {"tool": "bash", "call_id": "c"}
    )
    args = __import__("argparse").Namespace(
        why=True, json=False, all=False, task=str(tmp_path / "task-1.jsonl"),
        workflow_path=None,
    )

    code = xenon_main._cmd_replay("replay", str(tmp_path / "task-1.jsonl"), args)

    out = capsys.readouterr().out
    assert code == 0
    assert "未交付" in out
    assert "outcome=unknown" in out


def test_step_verdicts_are_facts_only_when_unsatisfied() -> None:
    ledger = _ledger()
    _append(ledger, EventKind.STEP_VERDICT, obligation_id="c1", status="satisfied")
    assert why(ledger.read())["facts"] == []

    _append(
        ledger, EventKind.STEP_VERDICT, obligation_id="c2", status="violated", reason="no fact"
    )

    facts = why(ledger.read())["facts"]
    assert len(facts) == 1
    assert "violated" in facts[0]["text"]
    assert "no fact" in facts[0]["text"]


def test_a_bare_violated_verdict_still_names_its_obligation() -> None:
    ledger = _ledger()
    _append(ledger, EventKind.STEP_VERDICT, obligation_id="c9", status="unknown")

    assert "c9" in why(ledger.read())["facts"][0]["text"]


def test_an_approved_approval_decides_nothing() -> None:
    ledger = _ledger()
    _append(ledger, EventKind.USER_APPROVAL, approved=True, reason="ok")
    _append(ledger, EventKind.POLICY_DECISION, kind="allow", reason="read is allowed")

    assert why(ledger.read())["facts"] == []


def test_a_denial_without_a_reason_is_not_a_fact() -> None:
    ledger = _ledger()
    _append(ledger, EventKind.USER_APPROVAL, approved=False, reason="")

    assert why(ledger.read())["facts"] == []


def test_a_pending_approval_ranks_below_a_veto() -> None:
    ledger = _ledger()
    _append(ledger, EventKind.POLICY_DECISION, kind="require_approval", reason="needs ok")
    _append(ledger, EventKind.POLICY_DECISION, kind="veto", reason="stalled")

    weights = {f["text"].split(":")[0]: f["weight"] for f in why(ledger.read())["facts"]}

    assert weights["veto"] == 5
    assert weights["require_approval"] == 2


def test_a_three_part_scope_is_ellipsised() -> None:
    ledger = _ledger()
    _append(
        ledger,
        EventKind.POLICY_DECISION,
        kind="veto",
        reason="needs more",
        scope=["shell", "verify", "edit"],
    )

    assert ", …）" in why(ledger.read())["facts"][0]["text"]


def test_a_binding_failure_is_a_fact() -> None:
    ledger = _ledger()
    _append(ledger, EventKind.BINDING_FAILED, reason="no candidate for capability VERIFY")

    fact = why(ledger.read())["facts"][0]
    assert fact["kind"] == "binding_failed"
    assert "no candidate" in fact["text"]


def test_open_debt_is_rendered() -> None:
    ledger = _ledger()
    _append(ledger, EventKind.DEBT_OPENED, obligation_id="e1", reason="no test run")

    assert "未兑现   no test run" in render_why(why(ledger.read()))


def test_the_cli_json_flag_is_parseable(tmp_path, capsys):
    from xenon import main as xenon_main

    path = tmp_path / "task-1.jsonl"
    ledger = Ledger(path, "task-1")
    ledger.append(
        EventKind.TOOL_INTERRUPTED, EventSource.RUNTIME, {"tool": "bash", "call_id": "c"}
    )
    args = __import__("argparse").Namespace(
        why=True, json=True, all=False, task=str(path), workflow_path=None
    )

    assert xenon_main._cmd_replay("replay", str(path), args) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["status"] == "not delivered"


def test_malformed_payloads_are_ignored_not_crashed() -> None:
    """A ledger written by an older version can carry odd shapes."""

    ledger = _ledger()
    ledger.append(EventKind.TOOL_RECEIPT, EventSource.TOOL, {"receipt": "not-a-dict"})
    _append(ledger, EventKind.TOOL_RECEIPT, receipt={"tool": "read", "status": "ok"})
    _append(ledger, EventKind.POLICY_DECISION, kind="veto", reason="")
    _append(ledger, EventKind.USER_APPROVAL, approved=False, reason="denied by user")

    facts = why(ledger.read())["facts"]

    assert [fact["kind"] for fact in facts] == ["user_approval"]
    assert "denied by user" in facts[0]["text"]


def test_a_delivered_run_does_not_list_resolved_hiccups() -> None:
    """A debt that was paid, or a verdict that was repaired, did not decide the
    outcome — a run that delivered proves it.  Listing them under 决定性事实
    made a healthy run look broken (seen on a real delivery)."""

    ledger = _ledger()
    _append(ledger, EventKind.STEP_VERDICT, obligation_id="e4", status="violated", reason="no changed file fact")
    _append(ledger, EventKind.DEBT_OPENED, obligation_id="e4", reason="no changed file fact")
    _append(ledger, EventKind.DEBT_CLOSED, obligation_id="e4")
    _append(
        ledger,
        EventKind.DELIVERED,
        claims=[{"claim_id": "c1", "kind": "file_changed", "target": "a.py"}],
        verdicts=[{"obligation_id": "c1", "status": "satisfied", "stage": "v2"}],
        finalize={"commit": "abc", "verified_paths": ["a.py"]},
    )
    _append(ledger, EventKind.FINALIZED, commit="abc", evidence_status="verified")

    data = why(ledger.read())

    assert data["delivered"] is True
    assert data["facts"] == []
    assert "决定性事实 无" in render_why(data)
    assert "1/1 条声明有回执" in render_why(data)


def test_an_open_debt_still_shows_on_a_blocked_run() -> None:
    ledger = _ledger()
    _append(ledger, EventKind.DEBT_OPENED, obligation_id="e1", reason="no test run")
    _append(ledger, EventKind.DEBT_OPENED, obligation_id="e2", reason="already paid")
    _append(ledger, EventKind.DEBT_CLOSED, obligation_id="e2")

    facts = why(ledger.read())["facts"]

    assert [fact["text"] for fact in facts] == ["e1: no test run"]


def test_an_answered_approval_decides_nothing() -> None:
    """A question and its answer are one episode, not two facts.

    Found by pointing ``xenon_blocking_reason`` at a real delivered ledger:
    the run asked for approval, got it, ran the test and delivered — and the
    report explained that success with the approval request it had already
    answered, with an empty ``next_step`` beside it.
    """

    ledger = _ledger()
    _append(ledger, EventKind.TASK_STARTED, objective="fix and ship")
    _append(
        ledger,
        EventKind.POLICY_DECISION,
        kind="require_approval",
        reason="verify requires approval",
        scope=["verify", "pytest -q"],
    )
    _append(
        ledger,
        EventKind.USER_APPROVAL,
        approved=True,
        reason="verify requires approval",
        scope=["verify", "pytest -q"],
        tool="verify",
    )
    _append(ledger, EventKind.DELIVERED, answer="done", claims=[], verdicts=[])
    _append(ledger, EventKind.FINALIZED, commit="abc1234", evidence_status="verified")

    data = why(ledger.read())

    assert data["delivered"] is True
    assert data["facts"] == []
    assert data["reason"] == ""
    assert data["next_step"] == ""


def test_a_question_nobody_answered_is_still_the_reason() -> None:
    ledger = _ledger()
    _append(
        ledger,
        EventKind.POLICY_DECISION,
        kind="require_approval",
        reason="verify requires approval",
        scope=["verify", "pytest -q"],
    )

    data = why(ledger.read())

    assert "verify requires approval" in data["reason"]
    assert data["facts"][0]["kind"] == "policy_decision"


def test_an_approval_for_another_scope_does_not_close_the_question() -> None:
    ledger = _ledger()
    _append(
        ledger,
        EventKind.POLICY_DECISION,
        kind="require_approval",
        reason="shell needs approval",
        scope=["shell", "rm -rf build"],
    )
    _append(
        ledger,
        EventKind.USER_APPROVAL,
        approved=True,
        reason="ok",
        scope=["edit"],
    )

    data = why(ledger.read())

    assert [fact["kind"] for fact in data["facts"]] == ["policy_decision"]


def test_a_denied_approval_is_the_reason_not_the_question() -> None:
    ledger = _ledger()
    _append(
        ledger,
        EventKind.POLICY_DECISION,
        kind="require_approval",
        reason="verify requires approval",
        scope=["verify"],
    )
    _append(
        ledger,
        EventKind.USER_APPROVAL,
        approved=False,
        reason="verify requires approval",
        scope=["verify"],
    )

    data = why(ledger.read())

    assert data["reason"] == "审批未通过：verify requires approval"
    assert [fact["kind"] for fact in data["facts"]] == ["user_approval"]


def test_a_crashed_run_is_a_fact_and_carries_its_own_advice() -> None:
    """Observed through MCP: the reason line named the provider error while
    "决定性事实 无" sat right under it — so `facts` and `next_step` (the parts
    a caller can act on) said nothing at all.
    """

    ledger = _ledger()
    _append(ledger, EventKind.TASK_STARTED, objective="try it")
    _append(
        ledger,
        EventKind.STATE_TRANSITION,
        **{
            "from": "thinking",
            "to": "failed",
            "reason": "strategy error (llm): Client error '402 Payment Required'",
            "failure": {"kind": "llm", "code": "HTTPStatusError", "retryable": False},
        },
    )

    data = why(ledger.read())

    assert data["delivered"] is False
    assert [fact["kind"] for fact in data["facts"]] == ["state_transition"]
    assert "402" in data["facts"][0]["text"]
    # The advice is the run-failure one (account problem, do not retry), not
    # the tool-failure table's advice.
    assert "额度" in data["next_step"]
    assert "不可重试" in data["next_step"]


def test_a_retryable_run_failure_says_it_can_be_retried() -> None:
    ledger = _ledger()
    _append(
        ledger,
        EventKind.STATE_TRANSITION,
        **{
            "from": "thinking",
            "to": "failed",
            "reason": "strategy error (network): connection reset",
            "failure": {"kind": "network", "retryable": True},
        },
    )

    data = why(ledger.read())

    assert "可以重试" in data["next_step"]


def test_an_ordinary_phase_change_is_not_a_fact() -> None:
    ledger = _ledger()
    _append(
        ledger,
        EventKind.STATE_TRANSITION,
        **{"from": "intake", "to": "running", "reason": "intake complete"},
    )

    assert why(ledger.read())["facts"] == []


def test_a_permission_veto_carries_run_level_advice() -> None:
    """Observed live on a read-only MCP server: the veto facts were right and
    `next_step` was empty, because the veto never reached the advice table.
    """

    ledger = _ledger()
    _append(
        ledger,
        EventKind.POLICY_DECISION,
        kind="veto",
        reason="read-only mode",
        scope=["edit", "probe.txt"],
    )
    _append(
        ledger,
        EventKind.STATE_TRANSITION,
        **{"from": "running", "to": "blocked", "reason": "read-only mode"},
    )

    data = why(ledger.read())

    veto = next(fact for fact in data["facts"] if fact["kind"] == "policy_decision")
    # `cause` is written by the kernel where the decision is made.  A ledger
    # from before causes existed has none, and the honest answer is "unknown" —
    # not a code inferred from the sentence.
    assert veto["advice_input"] == {
        "run_blocked": "read-only mode",
        "cause": "unknown",
    }
    # The caller needs "raise the permission", not the loop's advice to ask the
    # model for an escalation it can no longer act on.
    assert "--permission" in data["next_step"]
    assert "request_escalation" not in data["next_step"]


def test_proof_names_the_obligations_that_earned_the_label() -> None:
    """`evidence: verified` needs a denominator a reader can see.

    Observed live: a run whose only obligation was `no_stray_changes`, satisfied
    by a workspace probe, reported `evidence=verified` with `claims: 0` — and a
    reader had no way to tell that from a run whose edits were bound to file
    facts.  The coverage is already in the ledger; refusing to project it is
    what made the label over-read.
    """

    ledger = _ledger()
    _append(ledger, EventKind.TASK_STARTED, objective="reply with two characters")
    _append(
        ledger,
        EventKind.AUDIT_REPORTED,
        scope="final",
        claims=[],
        coverage=[
            {
                "obligation_id": "e1",
                "kind": "no_stray_changes",
                "target": ".",
                "status": "bound",
                "fact_ids": ["fact-6-workspace"],
                "source": "binder",
                "reason": "",
            }
        ],
        gaps=[],
        debt=[],
    )
    _append(
        ledger,
        EventKind.DELIVERED,
        answer="可以",
        claims=[],
        verdicts=[],
        finalize={"commit": None, "verified_paths": []},
    )
    _append(ledger, EventKind.FINALIZED, commit=None, evidence_status="verified")

    proof = why(ledger.read())["proof"]

    assert proof["claims"] == 0
    assert proof["obligations"] == [
        {
            "id": "e1",
            "kind": "no_stray_changes",
            "target": ".",
            "status": "bound",
            "fact_ids": ["fact-6-workspace"],
        }
    ]


def test_a_delivered_run_without_coverage_says_none() -> None:
    ledger = _ledger()
    row = {"obligation_id": "old", "status": "bound"}
    _append(ledger, EventKind.AUDIT_REPORTED, scope="preflight", coverage=[row])
    _append(ledger, EventKind.AUDIT_REPORTED, scope="final", coverage=[])
    _append(ledger, EventKind.DELIVERED, answer="x", claims=[], verdicts=[])
    assert why(ledger.read())["proof"]["obligations"] == []
    _append(ledger, EventKind.AUDIT_REPORTED, scope="final", coverage=[row])
    assert why(ledger.read())["proof"]["obligations"] == []


def test_a_failure_transition_without_a_reason_decides_nothing() -> None:
    ledger = _ledger()
    _append(
        ledger,
        EventKind.STATE_TRANSITION,
        **{"from": "thinking", "to": "failed", "reason": ""},
    )

    assert why(ledger.read())["facts"] == []


def test_a_malformed_coverage_entry_does_not_break_the_proof() -> None:
    ledger = _ledger()
    _append(
        ledger,
        EventKind.AUDIT_REPORTED,
        scope="final",
        claims=[],
        coverage=["not-an-object", {"obligation_id": "e1", "kind": "file_changed"}],
        gaps=[],
        debt=[],
    )
    _append(ledger, EventKind.DELIVERED, answer="x", claims=[], verdicts=[])

    rows = why(ledger.read())["proof"]["obligations"]

    assert rows[0] == {}
    assert rows[1]["id"] == "e1"


def test_an_aborted_run_carries_its_own_code_not_a_failure_kind() -> None:
    """`aborted` has no failure envelope; its cause is whatever wrote it."""

    ledger = _ledger()
    _append(
        ledger,
        EventKind.STATE_TRANSITION,
        **{"from": "running", "to": "aborted", "reason": "model call cancelled",
           "cause": "needs_user_input"},
    )

    data = why(ledger.read())

    assert data["code"] == "needs_user_input"
    fact = data["facts"][0]
    assert fact["advice_input"]["cause"] == "needs_user_input"
    assert "run_failure" not in fact["advice_input"]


def test_latest_run_explains_only_current_blockers_but_preserves_cost(tmp_path):
    from xenon.replay import blocking_reason, metrics

    path = tmp_path / "again.jsonl"
    ledger = Ledger(path, "again")
    _append(ledger, EventKind.TASK_STARTED, objective="first")
    _append(ledger, EventKind.MODEL_USAGE, total_tokens=21)
    _append(ledger, EventKind.POLICY_DECISION, kind="veto", reason="old veto")
    _append(ledger, EventKind.DEBT_OPENED, obligation_id="old", reason="old gap")
    _append(ledger, EventKind.DELIVERED, answer="done", finalize={"verified_paths": ["old.py"]})
    _append(ledger, EventKind.FINALIZED, commit="abc", evidence_status="verified")
    _append(ledger, EventKind.STATE_TRANSITION, to="finalized", reason="old outcome")
    assert why(ledger.read())["delivered"]
    assert "old veto" in blocking_reason(path)

    _append(ledger, EventKind.TASK_STARTED, objective="second")
    boundary = ledger.watermark()
    current = why(iter(ledger.read()))
    assert not current["delivered"]
    assert not current["proof"] and not current["facts"]
    assert not current["reason"] and not current["open_debt"]
    assert not blocking_reason(path)
    _append(ledger, EventKind.DEBT_OPENED, obligation_id="new", reason="new gap")
    _append(ledger, EventKind.MODEL_USAGE, total_tokens=13)
    current = why(ledger.read())
    assert current["open_debt"] == ["new gap"]
    assert [fact["seq"] for fact in current["facts"]] == [boundary + 1]
    totals = metrics(ledger.read())
    assert totals["events"] == current["events"] == ledger.watermark()
    assert totals["tokens"] == 34 and totals["model_calls"] == 2
    assert totals["open_debt"] == ["new"]
    assert not totals["accepted"] and not totals["finalize_sha"]
    assert not totals["final_phase"] and not totals["final_reason"]
    assert not totals["evidence_status"]
