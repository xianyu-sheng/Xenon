"""End-to-end kernel smoke: real catalog, gateway, ledger and controller (#195/#196)."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.kernel.fakes import ScriptedStrategy
from tests.platform_utils import git, init_git
from xenon.catalog.catalog import ToolCatalog
from xenon.catalog.finalizer import GitFinalizer
from xenon.catalog.gateway import LegacyToolGateway
from xenon.catalog.specs import CORE_SPECS
from xenon.kernel.contracts import (
    Budget,
    CallTool,
    Capability,
    Finish,
    TaskSpec,
    ToolIntent,
)
from xenon.kernel.controller import VerificationController
from xenon.kernel.policies import PermissionPolicy
from xenon.kernel.runtime import LoopRuntime
from xenon.ledger.events import EventKind
from xenon.ledger.store import Ledger


@pytest.mark.e2e
def test_real_calc_task_is_delivered_with_facts(tmp_path: Path) -> None:
    (tmp_path / "calc").mkdir()
    (tmp_path / "tests").mkdir()
    init_git(tmp_path)

    ledger = Ledger.in_memory("t1")
    runtime = LoopRuntime(
        catalog=ToolCatalog(CORE_SPECS, "core"),
        gateway=LegacyToolGateway(
            specs=CORE_SPECS,
            workspace=tmp_path,
            policy=PermissionPolicy(workspace=str(tmp_path)),
        ),
        controller=VerificationController(),
        ledger=ledger,
        policies=(PermissionPolicy(workspace=str(tmp_path)),),
    )
    spec = TaskSpec(
        task_id="t1",
        objective="add a function and test it",
        workspace=str(tmp_path),
        budget=Budget(max_steps=10),
    )
    script = ScriptedStrategy(
        [
            CallTool(
                ToolIntent(
                    capability=Capability.EDIT,
                    params={
                        "files": [
                            {
                                "path": "calc/add.py",
                                "content": "def add(a, b):\n    return a + b\n",
                            },
                            {
                                "path": "tests/test_add.py",
                                "content": (
                                    "from calc.add import add\n\n"
                                    "def test_add():\n"
                                    "    assert add(1, 2) == 3\n"
                                ),
                            },
                        ]
                    },
                )
            ),
            CallTool(
                ToolIntent(
                    capability=Capability.SHELL,
                    params={"command": "git add ."},
                )
            ),
            CallTool(
                ToolIntent(
                    capability=Capability.VERIFY,
                    params={"command": "python -m pytest tests/test_add.py -q"},
                )
            ),
            CallTool(
                ToolIntent(
                    capability=Capability.VCS,
                    params={"command": "git commit -m add"},
                )
            ),
            Finish("done"),
        ]
    )

    result = runtime.run(spec, script)

    assert result.accepted is True
    assert result.finalize_sha
    assert result.evidence_status.value == "verified"
    assert (tmp_path / "calc" / "add.py").exists()
    receipts = ledger.read(EventKind.TOOL_RECEIPT)
    assert receipts
    assert ledger.verify().valid


@pytest.mark.e2e
def test_true_finalizer_creates_the_verified_commit(tmp_path: Path) -> None:
    (tmp_path / "calc").mkdir()
    (tmp_path / "tests").mkdir()
    init_git(tmp_path)

    ledger = Ledger.in_memory("t1")
    policy = PermissionPolicy(workspace=str(tmp_path))
    runtime = LoopRuntime(
        catalog=ToolCatalog(CORE_SPECS, "core"),
        gateway=LegacyToolGateway(
            specs=CORE_SPECS,
            workspace=tmp_path,
            policy=policy,
        ),
        controller=VerificationController(),
        ledger=ledger,
        policies=(policy,),
        finalizer=GitFinalizer(tmp_path),
    )
    spec = TaskSpec(
        task_id="t1",
        objective="add a function and test it",
        workspace=str(tmp_path),
        budget=Budget(max_steps=10),
    )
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
    script = ScriptedStrategy(
        [
            CallTool(
                ToolIntent(
                    capability=Capability.EDIT,
                    params={
                        "files": [
                            {"path": "calc/add.py", "content": add_source},
                            {
                                "path": "tests/test_add.py",
                                "content": test_source,
                            },
                        ]
                    },
                )
            ),
            CallTool(
                ToolIntent(
                    capability=Capability.VERIFY,
                    params={"command": "python -m pytest tests/test_add.py -q"},
                )
            ),
            Finish("done"),
        ]
    )

    result = runtime.run(spec, script)

    assert result.accepted is True
    assert result.finalize_sha
    assert git(tmp_path, "status", "--porcelain").stdout.strip() == ""
    assert "xenon:" in git(tmp_path, "log", "-1", "--pretty=%s").stdout
