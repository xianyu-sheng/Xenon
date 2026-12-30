"""`/chain` — one tool call's causal line (#447).

Four shapes the issue asks to lock down: a normal call, a call stopped by policy
before it started, a call with no receipt (crash), and a call whose fact is later
cited by a claim.  The fourth one is why this projection exists: "this receipt
proved something" is only checkable if you can see who cited it.

The rule this file defends hardest: **no receipt means `unknown`**. An interrupted
call may or may not have run, and reporting it as a success is exactly the class
of lie Xenon exists to prevent.
"""

from __future__ import annotations

import json
from pathlib import Path

import xenon.kernel  # noqa: F401 — ledger<->kernel import cycle
from xenon.ledger.events import EventKind, EventSource
from xenon.ledger.store import Ledger
from xenon.replay import render_chain, tool_chain


def _ledger(tmp_path: Path) -> Ledger:
    return Ledger(tmp_path / "chain.ledger.jsonl", "t1")


def _start(ledger: Ledger, call_id: str = "c1", tool: str = "bash") -> None:
    ledger.append(
        EventKind.STEP_STARTED,
        EventSource.RUNTIME,
        {"kind": "act", "intent": "run the tests"},
        step_id="s1",
    )
    ledger.append(
        EventKind.TOOL_STARTED,
        EventSource.RUNTIME,
        {"call_id": call_id, "tool": tool, "params": {"command": "pytest -q"}},
        step_id="s1",
    )


def _receipt(
    ledger: Ledger,
    *,
    call_id: str = "c1",
    tool: str = "bash",
    status: str = "ok",
    fact_ids: tuple[str, ...] = ("fact-1",),
) -> None:
    ledger.append(
        EventKind.TOOL_RECEIPT,
        EventSource.TOOL,
        {
            "receipt": {
                "receipt_id": f"r-{call_id}",
                "call_id": call_id,
                "task_id": "t1",
                "step_id": "s1",
                "tool": tool,
                "status": status,
                "exit_code": 0 if status == "ok" else 1,
                "effects": [],
                "declared_effects": ["command"],
                "observed_effects": ["command"],
                "raw_ref": "",
                "error": "" if status == "ok" else "boom",
            },
            "fact_ids": list(fact_ids),
        },
        step_id="s1",
    )


def test_a_normal_call_shows_trigger_effects_and_verdict(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    _start(ledger)
    _receipt(ledger)
    ledger.append(
        EventKind.STEP_VERDICT,
        EventSource.GATE,
        {
            "obligation_id": "test_passed",
            "stage": "v0",
            "status": "satisfied",
            "fact_ids": ["fact-1"],
            "reason": "receipt status ok",
        },
        step_id="s1",
    )

    data = tool_chain(ledger.read())
    selected = data["selected"]

    assert selected["call"]["tool"] == "bash"
    assert selected["call"]["status"] == "ok"
    assert selected["call"]["outcome_unknown"] is False
    assert selected["call"]["observed_effects"] == ["command"]
    assert selected["trigger"]["step_id"] == "s1"
    assert selected["trigger"]["intent"] == "run the tests"
    assert selected["verdict"]["status"] == "satisfied"


def test_a_vetoed_call_is_reported_as_an_attempt_not_a_call(tmp_path: Path) -> None:
    """The veto happens before dispatch: there is no call_id and nothing ran."""

    ledger = _ledger(tmp_path)
    _start(ledger, call_id="c1")
    ledger.append(
        EventKind.POLICY_DECISION,
        EventSource.GATE,
        {"kind": "veto", "reason": "read-only mode", "scope": ["edit"]},
        step_id="s1",
    )

    data = tool_chain(ledger.read(), tool="edit")

    assert data["selected"]["call"]["status"] == "vetoed"
    assert data["selected"]["call"]["call_id"] == ""
    assert data["selected"]["decisions"][0]["reason"] == "read-only mode"
    assert "被拒" in render_chain(data) or "vetoed" in render_chain(data)


def test_a_call_without_a_receipt_is_unknown_never_success(tmp_path: Path) -> None:
    """A crash between dispatch and receipt: the call may or may not have run."""

    ledger = _ledger(tmp_path)
    _start(ledger)

    selected = tool_chain(ledger.read())["selected"]

    assert selected["call"]["status"] == "unknown"
    assert selected["call"]["outcome_unknown"] is True
    assert "可能跑过" in render_chain({"selected": selected})


def test_an_interrupted_call_with_a_reason_is_still_unknown(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    _start(ledger)
    ledger.append(
        EventKind.TOOL_INTERRUPTED,
        EventSource.RUNTIME,
        {"call_id": "c1", "tool": "bash", "outcome": "unknown", "reason": "cancelled"},
        step_id="s1",
    )

    selected = tool_chain(ledger.read())["selected"]

    assert selected["call"]["outcome_unknown"] is True
    assert selected["call"]["status"] == "unknown"
    assert selected["call"]["error"] == "cancelled"


def test_a_fact_cited_by_a_later_claim_shows_up_as_reuse(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    _start(ledger)
    _receipt(ledger)
    ledger.append(
        EventKind.CLAIM_RESOLVED,
        EventSource.GATE,
        {
            "claim_id": "claim-1",
            "status": "bound",
            "fact_ids": ["fact-1"],
            "reason": "matched a receipt",
            "candidates": [],
        },
    )

    selected = tool_chain(ledger.read())["selected"]

    assert selected["reused_by"] == [
        {"seq": selected["reused_by"][0]["seq"], "kind": "claim_resolved",
         "detail": "claim-1 → bound"}
    ]
    assert "被引用" in render_chain({"selected": selected})


def test_tool_filter_lists_every_call_of_that_tool_in_order(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    _start(ledger, call_id="c1")
    _receipt(ledger, call_id="c1")
    _start(ledger, call_id="c2")
    _receipt(ledger, call_id="c2", status="failed")

    data = tool_chain(ledger.read(), tool="bash")

    assert [row["call"]["call_id"] for row in data["rows"]] == ["c1", "c2"]
    assert [row["call"]["status"] for row in data["rows"]] == ["ok", "failed"]


def test_an_unknown_call_id_says_what_exists(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    _start(ledger)

    data = tool_chain(ledger.read(), call_id="nope")

    assert data["selected"] is None
    assert "c1" in data["calls"]
    assert "没有匹配" in data["note"]


# ── the edges the first version got wrong, plus selection by seq ────────────


def test_selection_by_seq_uses_the_call_at_or_before_it(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    _start(ledger, call_id="c1")
    _receipt(ledger, call_id="c1")
    _start(ledger, call_id="c2")

    selected = tool_chain(ledger.read(), seq=99)["selected"]

    assert selected["call"]["call_id"] == "c2"


def test_a_receipt_whose_start_was_compacted_away_still_pairs(tmp_path: Path) -> None:
    """Compaction can drop `tool_started`; the receipt is still a fact."""

    ledger = _ledger(tmp_path)
    _receipt(ledger, call_id="orphan", fact_ids=())

    selected = tool_chain(ledger.read())["selected"]

    assert selected["call"]["call_id"] == "orphan"
    assert selected["call"]["status"] == "ok"
    # No fact ids: nothing can cite it later, and nothing is invented.

    assert selected["reused_by"] == []


def test_a_decision_without_a_scope_is_not_attributed(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    _start(ledger)
    ledger.append(
        EventKind.POLICY_DECISION,
        EventSource.GATE,
        {"kind": "veto", "reason": "no scope here"},
    )

    data = tool_chain(ledger.read(), tool="bash")

    assert data["selected"]["call"]["call_id"] == "c1"
    assert data["rows"] == []


def test_a_veto_about_the_open_call_is_not_counted_as_a_second_attempt(
    tmp_path: Path,
) -> None:
    ledger = _ledger(tmp_path)
    _start(ledger, call_id="c1", tool="bash")
    ledger.append(
        EventKind.POLICY_DECISION,
        EventSource.GATE,
        {"kind": "veto", "reason": "read-only mode", "scope": ["bash"]},
        step_id="s1",
    )

    data = tool_chain(ledger.read(), tool="bash")

    # One match comes back as `selected`; the point is that the veto did not
    # spawn a second "attempt" row for the same refusal.
    assert data["selected"]["call"]["call_id"] == "c1"
    assert data["rows"] == []


def test_a_plan_step_is_used_as_the_trigger_context(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    ledger.append(
        EventKind.PLAN_ACCEPTED,
        EventSource.RUNTIME,
        {"steps": [{"id": "s1", "kind": "act", "intent": "run tests"}]},
    )
    _start(ledger)

    trigger = tool_chain(ledger.read())["selected"]["trigger"]

    assert trigger["plan_step"] == {"kind": "act", "intent": "run tests"}


def test_a_verdict_for_another_step_is_ignored(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    _start(ledger)
    _receipt(ledger)
    ledger.append(
        EventKind.STEP_VERDICT,
        EventSource.GATE,
        {"stage": "v0", "status": "satisfied", "fact_ids": [], "reason": "other"},
        step_id="s2",
    )

    assert tool_chain(ledger.read())["selected"]["verdict"] is None


def test_a_debt_that_cites_the_fact_shows_the_obligation(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    _start(ledger)
    _receipt(ledger)
    ledger.append(
        EventKind.DEBT_OPENED,
        EventSource.GATE,
        {"obligation_id": "test_passed", "fact_ids": ["fact-1"], "reason": "no test receipt"},
    )

    reuse = tool_chain(ledger.read())["selected"]["reused_by"]

    assert reuse[0]["kind"] == "debt_opened"
    assert reuse[0]["detail"] == "debt test_passed: no test receipt"


def test_the_card_shows_exit_code_and_error(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    _start(ledger)
    _receipt(ledger, status="failed")

    card = render_chain(tool_chain(ledger.read()))

    assert "退出码" in card
    assert "boom" in card


def test_an_empty_ledger_says_so_instead_of_returning_a_blank_card() -> None:
    data = tool_chain([])

    assert data["selected"] is None
    assert "没有工具调用" in render_chain(data)


def test_the_cli_prints_the_card_and_can_emit_json(tmp_path: Path, capsys) -> None:
    from xenon import main as main_mod

    ledger = _ledger(tmp_path)
    _start(ledger)
    _receipt(ledger)

    class _Args:
        json = False
        all = False
        chain = True
        tool = "bash"
        call_id = None
        seq = None

    assert main_mod._cmd_replay("replay", str(ledger.path), _Args()) == 0
    out = capsys.readouterr().out
    assert "bash" in out

    class _Json(_Args):
        json = True

    assert main_mod._cmd_replay("replay", str(ledger.path), _Json()) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["selected"]["call"]["tool"] == "bash"


def test_a_start_without_a_call_id_is_ignored(tmp_path: Path) -> None:
    """Malformed events must be skipped, not turned into a nameless call."""

    ledger = _ledger(tmp_path)
    ledger.append(
        EventKind.TOOL_STARTED,
        EventSource.RUNTIME,
        {"tool": "bash", "params": {}},
        step_id="s1",
    )
    _start(ledger, call_id="c1")
    _receipt(ledger, call_id="c1")

    data = tool_chain(ledger.read())

    assert data["calls"] == ["c1"]


def test_a_non_veto_decision_is_not_an_attempt(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    ledger.append(
        EventKind.POLICY_DECISION,
        EventSource.GATE,
        {"kind": "allow", "reason": "workspace edit", "scope": ["edit"]},
    )
    _start(ledger, call_id="c1")
    _receipt(ledger, call_id="c1")

    assert len(tool_chain(ledger.read(), tool="edit")["rows"]) == 0


def test_a_veto_without_a_scope_is_not_rendered_as_an_attempt(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    ledger.append(
        EventKind.POLICY_DECISION,
        EventSource.GATE,
        {"kind": "veto", "reason": "no scope to attribute"},
    )
    _start(ledger, call_id="c1")
    _receipt(ledger, call_id="c1")

    assert tool_chain(ledger.read(), tool="bash")["selected"]["call"]["call_id"] == "c1"


def test_several_calls_render_as_several_cards(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    _start(ledger, call_id="c1")
    _receipt(ledger, call_id="c1")
    _start(ledger, call_id="c2")
    _receipt(ledger, call_id="c2")

    cards = render_chain(tool_chain(ledger.read(), tool="bash"))

    assert cards.count("调用    bash") == 2


def test_an_approval_decision_before_the_receipt_is_attached(tmp_path: Path) -> None:
    """A `require_approval` decision happens between dispatch and receipt."""

    ledger = _ledger(tmp_path)
    _start(ledger)
    ledger.append(
        EventKind.POLICY_DECISION,
        EventSource.GATE,
        {"kind": "require_approval", "reason": "write requires approval", "scope": ["bash"]},
        step_id="s1",
    )
    ledger.append(
        EventKind.USER_APPROVAL,
        EventSource.USER,
        {"approved": True, "reason": "ok", "scope": ["bash"], "tool": "bash"},
        step_id="s1",
    )
    _receipt(ledger)

    decisions = tool_chain(ledger.read())["selected"]["decisions"]

    assert [item["kind"] for item in decisions] == ["policy_decision", "user_approval"]
    assert decisions[0]["reason"] == "write requires approval"
    # `user_approval` carries no `decision` field; `approved` is where it says so.
    assert decisions[1]["approved"] is True


def test_the_card_shows_the_verdict_line(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    _start(ledger)
    _receipt(ledger)
    ledger.append(
        EventKind.STEP_VERDICT,
        EventSource.GATE,
        {"stage": "v0", "status": "satisfied", "fact_ids": ["fact-1"], "reason": "ok"},
        step_id="s1",
    )

    assert "裁决    v0 satisfied" in render_chain(tool_chain(ledger.read()))


def test_the_cli_stats_command_prints_and_emits_json(tmp_path: Path, capsys) -> None:
    from xenon import main as main_mod

    ledger = _ledger(tmp_path)
    _start(ledger)
    _receipt(ledger)

    class _Args:
        json = False
        since = "all"
        stats_ledger_dir = str(tmp_path)

    assert main_mod._cmd_stats(_Args()) == 0
    assert "账本" in capsys.readouterr().out

    class _Json(_Args):
        json = True

    assert main_mod._cmd_stats(_Json()) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["window"]["readable"] == 1


def test_the_cli_stats_command_rejects_a_bad_window(tmp_path: Path, capsys) -> None:
    from xenon import main as main_mod

    class _Args:
        json = False
        since = "5x"
        stats_ledger_dir = str(tmp_path)

    assert main_mod._cmd_stats(_Args()) == 2
    assert "窗口" in capsys.readouterr().out


def test_the_cli_stats_command_says_when_the_directory_is_missing(
    tmp_path: Path, capsys
) -> None:
    from xenon import main as main_mod

    class _Args:
        json = False
        since = "all"
        stats_ledger_dir = str(tmp_path / "nope")

    assert main_mod._cmd_stats(_Args()) == 2
    assert "不存在" in capsys.readouterr().out


def test_the_cli_stats_command_says_when_the_window_is_empty(
    tmp_path: Path, capsys
) -> None:
    from xenon import main as main_mod

    empty = tmp_path / "ledgers"
    empty.mkdir()

    class _Args:
        json = False
        since = "all"
        stats_ledger_dir = str(empty)

    assert main_mod._cmd_stats(_Args()) == 2
    assert "没有账本" in capsys.readouterr().out


def test_reused_call_id_preserves_occurrences_and_run_boundaries(tmp_path):
    ledger = _ledger(tmp_path)
    _start(ledger)
    _receipt(ledger)
    _start(ledger)
    rows = tool_chain(ledger.read(), call_id="c1")["rows"]
    assert [(r["call"]["seq"], r["call"]["status"]) for r in rows] == [(2, "ok"), (5, "unknown")]
    ledger.append(EventKind.TASK_STARTED, EventSource.RUNTIME, {"objective": "next"})
    _receipt(ledger)
    rows = tool_chain(ledger.read(), call_id="c1")["rows"]
    assert [(r["call"]["seq"], r["call"]["status"]) for r in rows] == [
        (2, "ok"), (5, "unknown"), (7, "ok")
    ]


def test_ambiguous_same_id_receipt_cannot_pick_a_winner(tmp_path):
    ledger = _ledger(tmp_path)
    _start(ledger)
    _start(ledger)
    _receipt(ledger)
    rows = tool_chain(ledger.read(), call_id="c1")["rows"]
    assert [r["call"]["seq"] for r in rows] == [2, 4, 5]
    assert all(r["call"]["outcome_unknown"] for r in rows[:2])
