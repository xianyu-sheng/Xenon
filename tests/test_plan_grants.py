"""`xenon exec --plan` authorizes only what the plan names (#467).

A plan is written by a human and declares `capability` + `params` per step, so
"may this command run?" was answered when the file was written.  Asking again in
a headless run is not a safety feature — nobody is there to answer, so the run
fails closed and the operator reaches for `--permission bypass`, which
authorizes everything.

These tests pin both halves: the plan authorizes its own steps, and it does not
authorize anything else.
"""

from __future__ import annotations

import json
from pathlib import Path

from xenon.harness.plan import parse_plan, plan_grants
from xenon.harness.runner import run_plan
from xenon.kernel.contracts import Capability, ToolIntent
from xenon.kernel.policies import PermissionMode, PermissionPolicy


def _workspace(tmp_path: Path) -> Path:
    workspace = tmp_path / "ws"
    (workspace / "tests").mkdir(parents=True)
    (workspace / "calc").mkdir(parents=True)
    (workspace / "calc" / "add.py").write_text(
        "def add(a, b):\n    return a - b\n", encoding="utf-8"
    )
    (workspace / "tests" / "test_add.py").write_text(
        "from calc.add import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n",
        encoding="utf-8",
    )
    return workspace


def _plan(**overrides) -> dict:
    plan = {
        "objective": "fix add() so the test passes",
        "steps": [
            {
                "id": 1,
                "kind": "edit",
                "capability": "edit",
                "params": {
                    "files": [
                        {"path": "calc/add.py", "content": "def add(a, b):\n    return a + b\n"}
                    ]
                },
                "expects": [{"id": "e1", "kind": "file_changed", "target": "calc/add.py"}],
            },
            {
                "id": 2,
                "kind": "verify",
                "capability": "verify",
                "params": {"command": "python -m pytest tests/test_add.py -q"},
                "depends_on": [1],
                "expects": [{"id": "t1", "kind": "test_passed", "target": "tests/test_add.py"}],
            },
        ],
    }
    plan.update(overrides)
    return plan


def test_the_documented_example_plan_now_delivers_with_the_default_mode(
    tmp_path: Path,
) -> None:
    """`--permission bypass` used to be mandatory; it must not be any more."""

    workspace = _workspace(tmp_path)
    plan = parse_plan(_plan())

    run = run_plan(
        plan,
        workspace=workspace,
        ledger_dir=tmp_path / "ledgers",
        permission=PermissionMode.AUTO_EDIT,
    )

    assert run.result.accepted is True
    # Before grants were derived from the plan this run stopped at step 2 with
    # `verify requires a grant` — a veto, which *is* recorded.
    vetoes = [
        json.loads(line)["payload"].get("reason", "")
        for line in run.ledger_path.read_text("utf-8").splitlines()
        if json.loads(line).get("kind") == "policy_decision"
    ]
    assert not [reason for reason in vetoes if "requires a grant" in reason], vetoes


def test_a_read_only_run_is_not_upgraded_by_its_plan(tmp_path: Path) -> None:
    """Grants are consulted before the read-only branch, so deriving one here
    would silently turn `read-only` into `auto-edit`."""

    workspace = _workspace(tmp_path)
    plan = parse_plan(_plan())

    run = run_plan(
        plan,
        workspace=workspace,
        ledger_dir=tmp_path / "ledgers",
        permission=PermissionMode.READ_ONLY,
    )

    assert run.result.accepted is False
    events = [json.loads(line) for line in run.ledger_path.read_text("utf-8").splitlines()]
    assert not any(e["kind"] == "tool_started" for e in events)
    refusals = [e["payload"] for e in events if e["payload"].get("decision") == "refuse"]
    assert len(refusals) == 1 and not refusals[0]["continued"]
    assert "return a - b" in (workspace / "calc/add.py").read_text()
    assert plan_grants(plan.proposal) != ()


def test_the_grant_names_the_plan_as_its_reason(tmp_path: Path) -> None:
    plan = parse_plan(_plan())

    grants = plan_grants(plan.proposal, task_id="task-123")

    assert grants
    assert {grant.reason for grant in grants} == {"plan:task-123"}


def test_only_commands_the_plan_declares_are_authorised(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    plan = parse_plan(_plan())
    grants = plan_grants(plan.proposal)

    policy = PermissionPolicy(
        mode=PermissionMode.AUTO_EDIT,
        workspace=str(workspace),
        grants=grants,
    )
    declared = ToolIntent(
        capability=Capability.VERIFY,
        params={"command": "python -m pytest tests/test_add.py -q"},
    )
    other = ToolIntent(
        capability=Capability.VERIFY,
        params={"command": "python -m pytest -q"},
    )

    decision = policy.check_intent(declared)
    assert decision.kind.value == "allow"
    # The reason on record says where the authorization came from: a plan a
    # human wrote, not `--permission bypass`.
    assert decision.reason.startswith("plan")
    # The plan said one command; the nearest neighbour is still refused.
    assert policy.check_intent(other).kind.value == "veto"


def test_a_plan_never_authorises_writes_or_the_network(tmp_path: Path) -> None:
    """A grant is consulted before the edit fence, so `edit` here would be a
    fence bypass rather than a convenience."""

    plan = parse_plan(
        _plan(
            steps=[
                {
                    "id": 1,
                    "kind": "edit",
                    "capability": "edit",
                    "params": {"files": [{"path": "a.py", "content": "x"}]},
                },
                {
                    "id": 2,
                    "kind": "inspect",
                    "capability": "remote",
                    "params": {"url": "https://example.com"},
                },
            ]
        )
    )

    capabilities = {grant.capability for grant in plan_grants(plan.proposal)}

    assert Capability.EDIT not in capabilities
    assert Capability.REMOTE not in capabilities


def test_a_free_form_step_is_not_authorised(tmp_path: Path) -> None:
    """The plan did not say what it runs, so it cannot authorise it."""

    plan = parse_plan(
        _plan(
            steps=[
                {"id": 1, "kind": "think", "params": {}},
                {
                    "id": 2,
                    "kind": "verify",
                    "capability": "verify",
                    "params": {"command": "pytest -q"},
                },
            ]
        )
    )

    grants = plan_grants(plan.proposal)

    assert [grant.target for grant in grants] == ["pytest -q"]


def test_hard_refusals_still_win_over_a_plan_grant(tmp_path: Path) -> None:
    """The plan authorises execution; it does not suspend the safety rules."""

    workspace = _workspace(tmp_path)
    policy = PermissionPolicy(
        mode=PermissionMode.AUTO_EDIT,
        workspace=str(workspace),
        grants=plan_grants(
            parse_plan(
                _plan(
                    steps=[
                        {
                            "id": 1,
                            "kind": "execute",
                            "capability": "shell",
                            "params": {"command": "rm -rf ."},
                        }
                    ]
                )
            ).proposal
        ),
    )

    decision = policy.check_intent(
        ToolIntent(capability=Capability.SHELL, params={"command": "rm -rf ."})
    )

    assert decision.kind.value in {"veto", "require_approval"}
    assert "destructive" in decision.reason


def test_the_plan_is_the_record_of_the_authorisation(tmp_path: Path) -> None:
    """No `grant_added` event: grants are memory, and the plan is already in the
    ledger (`plan_proposed` / `plan_accepted`), which is what a replay reads."""

    workspace = _workspace(tmp_path)
    ledger_dir = tmp_path / "ledgers"
    run = run_plan(
        parse_plan(_plan()),
        workspace=workspace,
        ledger_dir=ledger_dir,
    )

    kinds = [
        json.loads(line)["kind"] for line in run.ledger_path.read_text("utf-8").splitlines()
    ]

    assert "plan_accepted" in kinds
    assert "grant_added" not in kinds
