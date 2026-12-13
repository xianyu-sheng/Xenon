"""Headless harness vertical slice (#203)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from xenon.harness.plan import parse_plan
from xenon.harness.runner import run_plan
from xenon.kernel.policies import PermissionMode
from xenon.ledger.store import Ledger


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True
    )


def _repo(tmp_path: Path) -> None:
    (tmp_path / "calc").mkdir()
    (tmp_path / "tests").mkdir()
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "T")


def _plan_dict() -> dict:
    add_source = chr(10).join(
        ["def add(a, b):", "    return a + b"]
    ) + chr(10)
    test_source = chr(10).join(
        [
            "from calc.add import add",
            "",
            "def test_add():",
            "    assert add(1, 2) == 3",
        ]
    ) + chr(10)
    return {
        "objective": "add a function and test it",
        "analysis": "edit, verify, finalize",
        "steps": [
            {
                "id": 1,
                "kind": "edit",
                "capability": "edit",
                "params": {
                    "files": [
                        {"path": "calc/add.py", "content": add_source},
                        {"path": "tests/test_add.py", "content": test_source},
                    ]
                },
                "expects": [
                    {
                        "id": "edit-1",
                        "kind": "file_changed",
                        "target": "calc/add.py",
                    }
                ],
            },
            {
                "id": 2,
                "kind": "verify",
                "capability": "verify",
                "params": {"command": "python -m pytest tests/test_add.py -q"},
                "depends_on": [1],
                "expects": [
                    {
                        "id": "test-1",
                        "kind": "test_passed",
                        "target": "tests/test_add.py",
                    }
                ],
            },
        ],
    }


def test_run_plan_uses_real_workspace_ledger_and_finalizer(
    tmp_path: Path,
) -> None:
    _repo(tmp_path)
    plan = parse_plan(_plan_dict())

    run = run_plan(
        plan,
        workspace=tmp_path,
        ledger_dir=tmp_path.parent / f"{tmp_path.name}-ledger",
        task_id="harness-1",
        # A plan with a verify step executes a command; §8.1 asks before that.
        # The test asserts ledger/finalizer behavior, so it grants execution.
        permission=PermissionMode.BYPASS,
    )

    assert run.result.accepted is True
    assert run.result.finalize_sha
    assert run.ledger_path.exists()
    assert Ledger(run.ledger_path, "harness-1").verify().valid
    assert _git(tmp_path, "status", "--porcelain").stdout.strip() == ""
    assert "xenon:" in _git(tmp_path, "log", "-1", "--pretty=%s").stdout


def test_parse_plan_normalizes_common_step_kind_aliases() -> None:
    plan = parse_plan(
        {
            "objective": "create a file",
            "steps": [
                {
                    "id": 1,
                    "kind": "write",
                    "capability": "edit",
                    "params": {},
                }
            ],
        }
    )

    assert plan.proposal.steps[0].kind.value == "edit"


def test_parse_plan_normalizes_common_expectation_aliases() -> None:
    plan = parse_plan(
        {
            "objective": "create a file",
            "steps": [
                {
                    "id": 1,
                    "kind": "edit",
                    "capability": "edit",
                    "params": {},
                    "expects": [
                        {
                            "id": "e1",
                            "kind": "file_content_matches",
                            "target": "a.txt",
                        }
                    ],
                }
            ],
        }
    )

    assert plan.proposal.steps[0].expects[0].kind.value == "file_changed"


def test_xenon_exec_emits_jsonl_and_result(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _repo(repo)
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(_plan_dict()), encoding="utf-8")
    output = tmp_path / "result.json"
    ledger_dir = tmp_path / "ledger"

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "xenon",
            "exec",
            "--plan",
            str(plan_path),
            "--workspace",
            str(repo),
            "--ledger-dir",
            str(ledger_dir),
            "--task-id",
            "cli-task",
            # §8.1: a verify command asks before running.  This test is about
            # the JSONL/result contract, so it grants execution explicitly
            # instead of relying on the retired "safe runner" whitelist.
            "--permission",
            "bypass",
            "--jsonl",
            "--output",
            str(output),
        ],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )

    assert result.returncode == 0, result.stderr
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    assert lines
    events = [json.loads(line) for line in lines]
    assert all("seq" in event and "kind" in event for event in events)
    assert output.exists()
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["accepted"] is True
    assert (ledger_dir / "cli-task.jsonl").exists()


def test_run_plan_requires_a_model_for_free_form_steps(tmp_path) -> None:
    """A free-form step needs an actor; running it silently would be a lie."""

    import pytest

    from xenon.harness.plan import parse_plan

    _repo(tmp_path)
    plan = parse_plan(
        {
            "objective": "x",
            "steps": [{"id": 1, "kind": "edit", "targets": ["calc.py"]}],
        }
    )

    with pytest.raises(ValueError, match="model_config"):
        run_plan(plan, workspace=tmp_path)


def test_run_plan_uses_the_model_for_free_form_steps(tmp_path) -> None:
    """With a model the plan is submitted *and* its free steps have an actor."""

    from unittest.mock import patch

    from xenon.harness.llm import ModelConfig
    from xenon.harness.plan import parse_plan

    _repo(tmp_path)
    plan = parse_plan(
        {
            "objective": "x",
            "steps": [{"id": 1, "kind": "edit", "targets": ["calc.py"]}],
        }
    )
    captured: dict = {}

    def fake_run(objective, **kwargs):
        captured.update(kwargs)

        class _Run:
            class result:
                accepted = True
                answer = "ok"
                finalize_sha = None
                debt = ()
                phase = type("P", (), {"value": "finalized"})()

            ledger_path = tmp_path / "l.jsonl"
            task_id = "t"

        return _Run()

    with patch("xenon.harness.runner.run_task", fake_run):
        run_plan(
            plan,
            workspace=tmp_path,
            model_config=ModelConfig(model_id="test/fake"),
        )

    strategy = captured["strategy"]
    assert strategy.profile.follow_plan is False, (
        "a free-form step cannot be executed by blindly following the plan"
    )
    assert strategy.step_actor is not None


def test_fixed_plan_runs_failing_test_once_and_continues(tmp_path):
    from xenon.ledger.events import EventKind

    _repo(tmp_path)
    data = _plan_dict()
    data["steps"][0]["params"]["files"][0]["content"] = "def add(a,b): return a-b\n"
    data["steps"].append(
        {
            "id": 3,
            "kind": "inspect",
            "capability": "read",
            "params": {"file_path": "calc/add.py"},
            "depends_on": [2],
        }
    )
    run = run_plan(
        parse_plan(data),
        workspace=tmp_path,
        ledger_dir=tmp_path.parent / (tmp_path.name + "-logs"),
        task_id="fixed",
        permission=PermissionMode.BYPASS,
    )
    ledger = Ledger(run.ledger_path, "fixed")
    assert ledger.verify().valid
    assert [e.step_id for e in ledger.read(EventKind.TOOL_STARTED)] == ["1", "2", "3"]
    assert run.result.metrics["plan_rounds"] == 1
    assert run.result.evidence_status.value == "partial"
    assert not run.result.finalize_sha
    assert any(d.obligation.id == "test-1" for d in run.result.debt)
    assert any(
        "unchanged fixed action" in e.payload.get("reason", "")
        for e in ledger.read(EventKind.STEP_CLOSED)
    )


def test_fixed_plan_keeps_explicit_retest_after_edit(tmp_path):
    from xenon.ledger.events import EventKind

    _repo(tmp_path)
    data = _plan_dict()
    edit, test = data["steps"]
    fix = dict(
        edit,
        id=3,
        params={"files": [dict(edit["params"]["files"][0])]},
        expects=[dict(edit["expects"][0], id="fix")],
        depends_on=[2],
    )
    edit["params"]["files"][0]["content"] = "def add(a,b): return a-b\n"
    retest = dict(
        test, id=4, depends_on=[3], expects=[dict(test["expects"][0], id="retest")]
    )
    data["steps"].extend([fix, retest])
    run = run_plan(
        parse_plan(data),
        workspace=tmp_path,
        ledger_dir=tmp_path.parent / (tmp_path.name + "-logs"),
        task_id="fix",
        permission=PermissionMode.BYPASS,
    )
    rows = Ledger(run.ledger_path, "fix").read(EventKind.TOOL_RECEIPT)
    assert [(e.step_id, e.payload["receipt"]["status"]) for e in rows if e.step_id] == [
        ("1", "ok"),
        ("2", "failed"),
        ("3", "ok"),
        ("4", "ok"),
    ]
    assert run.result.evidence_status.value == "verified"
    assert run.result.finalize_sha


def test_fixed_plan_read_cannot_prove_a_write(tmp_path):
    from xenon.ledger.events import EventKind

    _repo(tmp_path)
    (tmp_path / "calc/add.py").write_text("x = 1\n")
    step = dict(
        id=1, kind="inspect", capability="read", params={"file_path": "calc/add.py"}
    )
    claim = dict(id="edit1", kind="file_changed", target="calc/add.py")
    for count in (1, 2):
        steps = (
            [dict(step, expects=[claim])] if count == 1 else [step, dict(step, id=2)]
        )
        task = f"reads-{count}"
        run = run_plan(
            parse_plan(dict(objective="inspect", steps=steps)),
            workspace=tmp_path,
            ledger_dir=tmp_path.parent / (tmp_path.name + "-logs"),
            task_id=task,
        )
        rows = Ledger(run.ledger_path, task).read(EventKind.TOOL_RECEIPT)
        assert [e.step_id for e in rows] == [str(i + 1) for i in range(count)]
        assert not run.result.finalize_sha
        if count == 1:
            assert run.result.evidence_status.value == "partial"
            assert any(item.obligation.id == "edit1" for item in run.result.debt)
