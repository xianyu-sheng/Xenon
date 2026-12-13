"""Temporary calculator repository and plan for harness integration tests."""

from __future__ import annotations

import subprocess
from pathlib import Path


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
