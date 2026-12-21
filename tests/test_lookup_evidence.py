"""Exercise the proposal, receipt, runtime and offline replay independently."""

import hashlib
import json
from dataclasses import replace

import pytest

from evals.basic_tasks import CASES, observed, run_case
from xenon.kernel.lookup import answer_fact, request, scalar
from xenon.ledger.events import EventKind, EventSource
from xenon.ledger.store import Ledger
from xenon.repl.runtime_adapter import ModelConfig, PermissionMode, RuntimeAdapter
from xenon.report import build_report


@pytest.mark.parametrize("case", CASES[:2])
def test_simple_read_uses_real_gateway_without_model(case):
    row = run_case(case)
    assert row["passed"] and row["calls"] == []
    assert row["tools"] == [("read", "ok")]
    assert row["evidence"] == "verified"


@pytest.mark.parametrize(
    "prompt",
    [
        None,
        "Read NUL.txt and return only the value of id.",
        "Read ../x.txt and return only the value of id.",
        "Read dir/x.txt and return only the value of id.",
        "读取 .env，只回答 token 的值。",
        "读取 a.txt，只回答 id 的值。然后修改它",
        "Read a.txt and return only the value of id. Then test.",
        "Read a.txt and return only the value of id..",
        "Read a.json and return only the value of id.",
        "Don't read a.txt and output only the value of id.",
        "读取 a.txt，只返回 id 和 name 的值。",
    ],
)
def test_uncertain_scope_is_not_a_lookup(prompt):
    assert request(prompt) is None
    assert request(CASES[0].prompt, prompt) is None


def execute(tmp_path, text):
    work = tmp_path / "project"
    work.mkdir(exist_ok=True)
    (work / "build.cfg").write_text(text, encoding="utf-8")
    phases = []

    def client(model, messages, **kwargs):
        phases.append(kwargs["cache_context"]["phase"])
        return json.dumps({"action": "finish", "answer": "001", "claims": []})

    run = RuntimeAdapter(
        workspace=work,
        ledger_dir=tmp_path / "logs",
        permission=PermissionMode.READ_ONLY,
        client=client,
        model_config=ModelConfig("test/fake"),
        finalize=False,
    ).run("Read build.cfg and return only the value of build_no.", task_id="build")
    return run, phases


@pytest.mark.parametrize(
    "text",
    [
        "build_no=001\nbuild_no=002\n",
        "build_no=001\nbuild_no=001\n",
        "build_no=001\n[another]\n",
        "build_no=001 # comment\n",
        "other=001\n",
        "build_no=\n",
        "build_no=001\x00",
        "build_no=001\n" + " " * 8192,
    ],
)
def test_ambiguous_input_cannot_verify_a_plausible_model_answer(tmp_path, text):
    run, phases = execute(tmp_path, text)
    assert phases == ["finisher"]
    assert run.result.answer == "001"
    assert run.result.evidence_status.value == "partial"
    assert not build_report(run.ledger_path)["status"]["answer_verified"]


def test_replay_uses_observed_bytes_and_rejects_an_inconsistent_snapshot(tmp_path):
    run, phases = execute(tmp_path, "x=red\nbuild_no = 001\n")
    assert not phases and run.result.answer == "001"
    (tmp_path / "project/build.cfg").write_text("build_no=009")
    status = build_report(run.ledger_path)["status"]
    assert status["answer_verified"] and status["lookup_fact_id"]
    path = run.ledger_path.with_suffix(".result.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    data["answer"] = "009"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert not build_report(run.ledger_path)["status"]["answer_verified"]


def test_proof_requires_a_single_linked_full_read_before_delivery(tmp_path):
    run, _ = execute(tmp_path, "build_no=001\n")
    events = Ledger.open(run.ledger_path).read()
    start = next(e for e in events if e.kind is EventKind.TOOL_STARTED)
    row = next(e for e in events if e.kind is EventKind.TOOL_RECEIPT)
    end = next(e for e in events if e.kind is EventKind.DELIVERED)
    assert answer_fact(events, "001") == row.payload["fact_ids"][0]
    assert not answer_fact(events, "1")
    assert not answer_fact(
        tuple(e for e in events if e.kind is not EventKind.STEP_VERDICT), "001"
    )
    for extra in [row, start, replace(start, kind=EventKind.TOOL_INTERRUPTED)]:
        assert not answer_fact((*events, extra), "001")
    for old, new in [
        (
            start,
            replace(
                start,
                payload={
                    **start.payload,
                    "params": {"file_path": "build.cfg", "max_lines": 1},
                },
            ),
        ),
        (start, replace(start, payload={**start.payload, "call_id": "other"})),
        (row, replace(row, source=EventSource.LLM)),
        (row, replace(row, task_id="other")),
        (row, replace(row, payload={**row.payload, "fact_ids": ["wrong"]})),
        (end, replace(end, payload={**end.payload, "answer": "002"})),
    ]:
        assert not answer_fact(tuple(new if e is old else e for e in events), "001")


@pytest.mark.parametrize(
    "root,path", [("/repo", "/repo/a.txt"), (r"D:\repo", r"D:\repo\a.txt")]
)
def test_exact_source_and_unclipped_content(root, path):
    text = "id=007\n"
    effect = dict(
        type="read",
        path=path,
        content=text,
        content_hash=hashlib.sha256(text.encode()).hexdigest(),
    )
    receipt = dict(tool="read", status="ok", effects=[effect])
    query = ("a.txt", "id")
    assert scalar(query, root, receipt) == "007"
    for other in ["A.txt", ".a.txt", "lib/a.txt", "../a.txt", "", "sub/../a.txt"]:
        assert not scalar(
            query, root, dict(receipt, effects=[dict(effect, path=other)])
        )
    for changes in [
        dict(effects=[None]),
        dict(effects=[dict(effect, type="network")]),
        dict(tool="search"),
        dict(status="failed"),
        dict(effects=[]),
        dict(effects=[effect, effect]),
        dict(effects=[dict(effect, content="id=00")]),
    ]:
        assert not scalar(query, root, dict(receipt, **changes))


def test_stale_observation_cannot_pass_the_benchmark(tmp_path):
    read = {
        "type": "read",
        "path": "settings.txt",
        "content": "release_id=cedar-7139\n",
    }
    ok = {"status": "ok", "effects": [read]}
    assert observed(CASES[0], tmp_path, [ok])
    for last in [
        dict(ok, status="failed"),
        dict(ok, effects=[dict(read, content="new")]),
        dict(ok, effects=[dict(read, path="sub/../settings.txt")]),
    ]:
        assert not observed(CASES[0], tmp_path, [ok, last])


def test_reused_task_id_cannot_inherit_a_correct_value(tmp_path):
    first, _ = execute(tmp_path, "build_no=001\n")
    assert build_report(first.ledger_path)["status"]["answer_verified"]
    second, phases = execute(tmp_path, "other=001\n")
    assert first.ledger_path == second.ledger_path
    assert phases == ["finisher"]
    assert second.result.answer == "001"
    status = build_report(second.ledger_path)["status"]
    assert status["lookup_fact_id"] is None and not status["answer_verified"]
    third, phases = execute(tmp_path, "build_no=003\n")
    assert not phases and third.result.answer == "003"
    assert build_report(third.ledger_path)["status"]["answer_verified"]


@pytest.mark.parametrize(
    "effects",
    [
        None,
        [None],
        [{}],
        [{"type": "search", "matches": [None]}],
        [{"type": "read", "path": "settings.txt"}],
    ],
)
def test_incomplete_observation_does_not_crash_or_pass(tmp_path, effects):
    assert not observed(CASES[0], tmp_path, [{"status": "ok", "effects": effects}])
