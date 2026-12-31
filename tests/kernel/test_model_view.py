"""ModelView projection tests (#197)."""

from __future__ import annotations

from dataclasses import dataclass

from xenon.harness.llm import render_state
from xenon.kernel.contracts import (
    Budget,
    Capability,
    Debt,
    EffectKind,
    ModelView,
    Obligation,
    PropositionKind,
    ReadFact,
    ReceiptStatus,
    Risk,
    SearchFact,
    TaskMode,
    TaskSpec,
    ToolReceipt,
    ToolSpec,
)
from xenon.kernel.view import build_model_view
from xenon.ledger.events import EventKind, EventSource
from xenon.ledger.store import Ledger

SPECS = (
    ToolSpec(
        name="inspect",
        pack="fake",
        capabilities=frozenset({Capability.READ}),
        effects=frozenset({EffectKind.READ}),
        risk=Risk.INFO,
        description="Read a file.",
    ),
    ToolSpec(
        name="mutate",
        pack="fake",
        capabilities=frozenset({Capability.EDIT}),
        effects=frozenset({EffectKind.FS_WRITE}),
        risk=Risk.WRITE,
        description="Write a file.",
    ),
    ToolSpec(
        name="check",
        pack="fake",
        capabilities=frozenset({Capability.VERIFY}),
        effects=frozenset({EffectKind.TEST_RUN}),
        risk=Risk.INFO,
        description="Run checks.",
    ),
    ToolSpec(
        name="record",
        pack="fake",
        capabilities=frozenset({Capability.VCS}),
        effects=frozenset({EffectKind.VCS_COMMIT}),
        risk=Risk.SENSITIVE,
        description="Record a commit.",
    ),
)


@dataclass
class FakeCatalog:
    specs_data: tuple[ToolSpec, ...] = SPECS

    def specs(self, profile: str = "core") -> tuple[ToolSpec, ...]:
        return self.specs_data


def _spec(mode: TaskMode = TaskMode.AUTO, *, max_tokens: int | None = None) -> TaskSpec:
    return TaskSpec(
        task_id="t1",
        objective="fix the calculator",
        workspace=".",
        mode=mode,
        budget=Budget(max_tokens=max_tokens, max_steps=20),
    )


def _receipt(
    identifier: str,
    *,
    status: ReceiptStatus = ReceiptStatus.OK,
    path: str = "calc/add.py",
    error: str = "",
) -> ToolReceipt:
    return ToolReceipt(
        receipt_id=identifier,
        call_id=f"call-{identifier}",
        task_id="t1",
        tool="mutate",
        status=status,
        effects=(ReadFact(path=path, content_hash="h"),),
        error=error,
    )


def _ledger_with(receipts: int, *, failed: bool = False) -> Ledger:
    ledger = Ledger.in_memory("t1")
    for index in range(receipts):
        ledger.append_receipt(
            _receipt(f"r-{index}", path=f"file-{index}.py")
        )
    if failed:
        ledger.append_receipt(
            _receipt("failed-1", status=ReceiptStatus.FAILED, error="boom")
        )
    return ledger


def test_tool_schema_and_system_prompt_come_from_catalog() -> None:
    view = build_model_view(
        spec=_spec(), catalog=FakeCatalog(), ledger=Ledger.in_memory("t1")
    )

    assert [tool["name"] for tool in view.tools] == [
        "inspect",
        "mutate",
        "check",
        "record",
    ]
    assert "inspect" in view.system
    assert "Capability catalog" in view.system
    assert "Action protocol" in view.system


def test_generic_prompt_does_not_advertise_actions_the_parser_rejects() -> None:
    """The phase protocol is appended after this prompt; it owns the list.

    The generic prompt used to name submit_plan/update_plan/request_verification,
    none of which parse_action accepts for an actor.  A model that followed the
    prompt got ``unsupported action`` (#202 translation-layer class).
    """

    view = build_model_view(
        spec=_spec(), catalog=FakeCatalog(), ledger=Ledger.in_memory("t1")
    )
    for action in ("submit_plan", "update_plan", "request_verification"):
        assert action not in view.system


def test_catalog_swap_changes_prompt_and_hash() -> None:
    ledger = Ledger.in_memory("t1")
    first = build_model_view(
        spec=_spec(), catalog=FakeCatalog(), ledger=ledger
    )
    renamed = (
        ToolSpec(
            name="peek",
            pack="fake",
            capabilities=frozenset({Capability.READ}),
            effects=frozenset({EffectKind.READ}),
            risk=Risk.INFO,
            description="Read a file.",
        ),
    )
    second = build_model_view(
        spec=_spec(), catalog=FakeCatalog(renamed), ledger=ledger
    )

    assert first.hash != second.hash
    assert "inspect" in first.system
    assert "inspect" not in second.system
    assert "peek" in second.system


def test_projection_is_byte_stable_for_same_inputs() -> None:
    ledger = _ledger_with(3)
    first = build_model_view(
        spec=_spec(), catalog=FakeCatalog(), ledger=ledger
    )
    second = build_model_view(
        spec=_spec(), catalog=FakeCatalog(), ledger=ledger
    )
    assert isinstance(first, ModelView)
    assert first.hash == second.hash
    assert first.system == second.system
    assert first.working_set == second.working_set


def test_chat_hides_tools_and_tool_receipts() -> None:
    ledger = _ledger_with(2)
    view = build_model_view(
        spec=_spec(TaskMode.CHAT), catalog=FakeCatalog(), ledger=ledger
    )

    assert view.tools == ()
    assert all(item["kind"] != "tool_receipt" for item in view.working_set)
    assert "No tools are available" in view.system


def test_budget_keeps_debt_and_failed_receipts() -> None:
    ledger = _ledger_with(40, failed=True)
    debt = Debt(
        obligation=Obligation(
            id="o1", kind=PropositionKind.TEST_PASSED, target="tests/test_calc.py"
        ),
        reason="missing test evidence",
    )
    view = build_model_view(
        spec=_spec(max_tokens=20),
        catalog=FakeCatalog(),
        ledger=ledger,
        debt=(debt,),
    )

    failed = [
        item
        for item in view.working_set
        if item["kind"] == "tool_receipt" and item["status"] == "failed"
    ]
    assert len(failed) == 1
    assert len(view.working_set) < 41
    # Debt is per-turn state, so it is not in the cached prefix; it is carried
    # on the view and rendered by `get_state`.
    assert "o1" not in view.system
    assert view.debt == (debt,)
    assert '"id":"o1"' in render_state(view, "state", {})


def test_read_content_is_visible_but_not_raw_tool_output() -> None:
    ledger = Ledger.in_memory("t1")
    ledger.append_receipt(
        ToolReceipt(
            receipt_id="read-1",
            call_id="call-read-1",
            task_id="t1",
            tool="inspect",
            status=ReceiptStatus.OK,
            effects=(
                ReadFact(
                    path="calc/add.py",
                    content_hash="h",
                    content="def add(a, b):\n    return a + b\n",
                ),
            ),
        )
    )
    view = build_model_view(
        spec=_spec(), catalog=FakeCatalog(), ledger=ledger
    )
    content = [
        effect.get("content")
        for item in view.working_set
        for effect in item.get("effects", ())
        if effect.get("type") == "read"
    ]
    assert content == ["def add(a, b):\n    return a + b\n"]


def test_working_set_does_not_copy_raw_tool_output() -> None:
    ledger = Ledger.in_memory("t1")
    ledger.append(
        EventKind.TOOL_RECEIPT,
        EventSource.TOOL,
        {
            "receipt": {
                "receipt_id": "r1",
                "tool": "inspect",
                "status": "ok",
                "effects": [],
            },
            "raw_output": "SECRET_RAW_TOOL_OUTPUT" * 1000,
        },
    )
    view = build_model_view(
        spec=_spec(), catalog=FakeCatalog(), ledger=ledger
    )
    assert "SECRET_RAW_TOOL_OUTPUT" not in repr(view.working_set)


def test_a_state_answer_is_visible_only_after_the_event_it_accompanies() -> None:
    """The turn renders ``state_read`` rows that *follow* its event.

    That is what keeps an answer beside the receipt instead of replacing it --
    and it is also a hard ordering requirement on the writer: an answer written
    before the receipt is ledgered and never shown.  A measured run asked "am I
    done?" every other turn, never received an answer, and re-read the same two
    files until the budget ran out.
    """

    from xenon.harness.llm import current_turn
    from xenon.kernel.view.base import trailing_state_reads

    ledger = Ledger.in_memory("t1")
    ledger.append(
        EventKind.TOOL_RECEIPT,
        EventSource.TOOL,
        {"receipt": {"tool": "inspect", "status": "ok", "effects": []}},
    )
    before = ledger.append(
        EventKind.STATE_READ, EventSource.LLM, {"text": "TOO EARLY"}
    )
    after = ledger.append(
        EventKind.STATE_READ, EventSource.LLM, {"text": "ANSWER"}
    )

    view = build_model_view(
        spec=_spec(), catalog=FakeCatalog(), ledger=ledger
    )
    shown = trailing_state_reads(view.working_set)

    # Both rows sit after the receipt, so both are part of this turn.  The
    # ordering rule is about the *receipt*, not about which answer is newest:
    # the turn is ``latest_respondable`` -- a row no model can act on never
    # becomes the turn -- and every state answer after it rides alongside.
    assert [item["seq"] for item in shown] == [before.seq, after.seq]
    turn = current_turn(view, instruction="go")
    assert "ANSWER" in turn
    assert "TOO EARLY" in turn


def test_a_tool_receipt_carries_its_output_into_the_working_set() -> None:
    """The model reads the receipt, so the receipt must show what the tool saw."""

    ledger = Ledger.in_memory("t1")
    ledger.append_receipt(
        ToolReceipt(
            receipt_id="r-git",
            call_id="call-git",
            task_id="t1",
            tool="git",
            status=ReceiptStatus.OK,
            observation="[command] success | exit=0\n M calc/add.py\ndirty.txt",
        )
    )

    view = build_model_view(spec=_spec(), catalog=FakeCatalog(), ledger=ledger)

    receipt = next(
        item for item in view.working_set if item.get("kind") == "tool_receipt"
    )
    assert "dirty.txt" in receipt["observation"]


def test_a_search_receipt_shows_what_it_found_and_how_much() -> None:
    """#432: a search receipt without its hits is a status code, not an answer."""

    ledger = Ledger.in_memory("t1")
    ledger.append_receipt(
        ToolReceipt(
            receipt_id="search-1",
            call_id="call-search-1",
            task_id="t1",
            tool="search",
            status=ReceiptStatus.OK,
            effects=(
                SearchFact(
                    query="mcpServers",
                    path=".",
                    matches=(
                        {"file": "a.json", "line": 3, "content": '"mcpServers": {}'},
                    ),
                    count=7,
                    truncated=True,
                    scanned=42,
                ),
            ),
        )
    )

    view = build_model_view(spec=_spec(), catalog=FakeCatalog(), ledger=ledger)

    receipt = next(
        item for item in view.working_set if item.get("kind") == "tool_receipt"
    )
    search = next(
        effect for effect in receipt["effects"] if effect.get("type") == "search"
    )
    assert search["count"] == 7, "工具找到的总数必须进入视图，而不是只剩本页条数"
    assert search["query"] == "mcpServers"
    assert search["truncated"] is True
    assert search["scanned"] == 42
    assert search["matches"][0]["file"] == "a.json"


def _read(identifier, body, *, path="calc.py", digest="h", **kwargs):
    return ToolReceipt(
        receipt_id=identifier,
        call_id=identifier,
        raw_ref="result-" + identifier,
        task_id="t1",
        tool=kwargs.pop("tool", "inspect"),
        status=kwargs.pop("status", ReceiptStatus.OK),
        effects=(ReadFact(path=path, content=body, content_hash=digest),),
        observation=kwargs.pop("observation", body.strip()),
        **kwargs,
    )


def test_reads_share_latest_body_without_rewriting_evidence():
    from xenon.harness.llm import (
        build_finish_messages,
        build_messages,
        build_plan_messages,
    )

    ledger = Ledger.in_memory("t1")
    body = "    unique_marker = 'retain indentation and newline'\n"
    ledger.append_receipt(_read("r1", body))
    ledger.append_receipt(_read("r2", body, tool="peek"))
    ledger.append_receipt(_read("r3", body))
    view = build_model_view(spec=_spec(), catalog=FakeCatalog(), ledger=ledger)
    first, second, last = view.working_set
    for row in (first, second):
        effect = row["effects"][0]
        assert effect["content_at_seq"] == last["seq"]
        assert "content" not in effect and "observation" not in row
        assert row["result_id"] == "result-" + row["receipt_id"]
        assert row["fact_ids"]
    assert last["effects"][0]["content"] == body
    for render in (build_finish_messages, build_plan_messages, build_messages):
        assert render(view)[-1]["content"].count("unique_marker") == 1
    assert render_state(view, "events", {"limit": 2}).count("unique_marker") == 1
    assert (
        view.hash
        == build_model_view(spec=_spec(), catalog=FakeCatalog(), ledger=ledger).hash
    )
    assert ledger.verify().valid
    for event in ledger.read():
        receipt = event.payload["receipt"]
        assert receipt["effects"][0]["content"] == body
        assert receipt["observation"] == body.strip()


def test_finish_sees_the_end_of_a_read_instead_of_a_duplicate_prefix():
    from xenon.harness.llm import build_finish_messages

    ledger = Ledger.in_memory("t1")
    body = "first_line\n" + "x" * 8700 + "\nlast_guard()\n"
    ledger.append_receipt(_read("r", body, observation=body[:3000]))
    view = build_model_view(spec=_spec(max_tokens=8192), catalog=FakeCatalog(), ledger=ledger)
    message = build_finish_messages(view)[-1]["content"]
    assert "last_guard()" in message and message.count("first_line") == 1
    row, = view.working_set
    assert row["effects"][0]["content"] == body
    assert "truncated" not in row["effects"][0]
    assert row["result_id"] == "result-r"
    assert ledger.read()[0].payload["receipt"]["observation"] == body[:3000]


def test_read_budget_preserves_warnings_and_honest_truncation():
    ledger = Ledger.in_memory("t1")
    body = "x" * 12000 + "last_guard()"
    ledger.append_receipt(_read("a", body, observation=body[:3000]))
    ledger.append_receipt(_read("b", body, observation="independent warning"))
    view = build_model_view(spec=_spec(max_tokens=50000), catalog=FakeCatalog(), ledger=ledger)
    first, second = view.working_set
    assert "observation" not in first
    assert second["observation"] == "independent warning"
    for row in view.working_set:
        effect = row["effects"][0]
        assert "last_guard()" not in effect["content"]
        cut = effect["truncated"]
        assert cut["shown_chars"] + cut["remaining_chars"] == len(body)
        assert row["result_id"]


def test_read_references_require_a_visible_matching_body():
    ledger = Ledger.in_memory("t1")
    body = "original" * 12
    for row in (
        _read("a", body, observation="separate warning"),
        _read("b", body, digest="other"),
        _read("c", body, path="other.py"),
        _read("d", body + "!"),
        _read("e", body, status=ReceiptStatus.FAILED, error="failed"),
        _read("f", body),
        _read("g", body * 100),
        _read("h", body * 100),
        _read("i", body, digest=""),
        _read("j", body, digest=""),
    ):
        ledger.append_receipt(row)
    view = build_model_view(
        spec=_spec(max_tokens=50000),
        catalog=FakeCatalog(),
        ledger=ledger,
        superseded=(6,),
    )
    rows = view.working_set
    assert len(rows) == 10
    assert all("content" in row["effects"][0] for row in rows)
    assert rows[0]["observation"] == "separate warning"
    assert rows[4]["error"] == "failed" and rows[4]["observation"] == body
    assert rows[5]["superseded"] and rows[5]["observation"] == body
    assert rows[6]["effects"][0]["truncated"]["remaining_chars"] > 0


def test_read_does_not_point_at_a_receipt_that_failed_to_fit():
    ledger = Ledger.in_memory("t1")
    body = "visible " * 24
    ledger.append_receipt(_read("small", body))
    ledger.append_receipt(_read("large", body, observation="warning " * 500))
    view = build_model_view(
        spec=_spec(max_tokens=550), catalog=FakeCatalog(), ledger=ledger
    )
    receipts = [r for r in view.working_set if r["kind"] == "tool_receipt"]
    assert len(receipts) == 1 and receipts[0]["receipt_id"] == "small"
    assert receipts[0]["effects"][0]["content"] == body


def test_resolved_gap_keeps_closure_and_reopening_even_under_pressure():
    ledger = Ledger.in_memory("t1")
    opened = dict(
        obligation_id="test", kind="test_passed", target="calc.py", reason="missing"
    )
    closed = dict(obligation_id="test", reason="verified by a later fact")
    ledger.append(EventKind.DEBT_OPENED, EventSource.GATE, opened)
    ledger.append(EventKind.DEBT_CLOSED, EventSource.GATE, closed)
    ledger.append(EventKind.DEBT_OPENED, EventSource.GATE, opened)

    def project(*superseded):
        return build_model_view(
            spec=_spec(max_tokens=1),
            catalog=FakeCatalog(),
            ledger=ledger,
            superseded=superseded,
        ).working_set

    resolved, current = project()
    assert resolved == dict(
        closed,
        seq=2,
        kind="debt_closed",
        opened_seq=1,
        target="calc.py",
        debt_kind="test_passed",
    )
    assert current["seq"] == 3 and current["reason"] == "missing"
    assert len(project(1)) == len(project(2)) == 3
    ledger.append(EventKind.DEBT_OPENED, EventSource.GATE, opened)
    ledger.append(EventKind.DEBT_CLOSED, EventSource.GATE, closed)
    assert [r["seq"] for r in project()] == [2, 3, 4, 5]
    assert ledger.verify().valid and len(ledger.read()) == 5
