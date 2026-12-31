"""Independent checks must not dirty a frozen task's repository."""

import json
import runpy
import sys
from pathlib import Path

import pytest

TRIALS = Path(__file__).resolve().parents[2] / "docs" / "evidence" / "task-execution"


@pytest.mark.e2e
@pytest.mark.parametrize("extra_file", [False, True])
def test_frozen_mileage_checks_leave_no_bytecode(tmp_path, monkeypatch, extra_file):
    monkeypatch.delenv("PYTHONDONTWRITEBYTECODE", raising=False)
    monkeypatch.delenv("PYTHONPYCACHEPREFIX", raising=False)
    monkeypatch.setenv("PYTEST_DEBUG_TEMPROOT", str(tmp_path))
    monkeypatch.setattr(sys, "path", sys.path.copy())
    script = runpy.run_path(str(TRIALS / "replay_trials.py"))
    cases = json.loads((TRIALS / "frozen_trials.json").read_text(encoding="utf8"))
    case = next(c for c in cases if c["name"] == "mileage")
    repo = tmp_path / "repo"
    if extra_file:
        original = script["check_tests"]

        def check_tests(repo, target, temp):
            result = original(repo, target, temp)
            if temp.name == "after-tests":
                (repo / "unexpected.py").write_text("extra", encoding="utf8")
            return result

        monkeypatch.setitem(script["exercise"].__globals__, "check_tests", check_tests)

    row = script["exercise"](case, tmp_path)
    assert row["oracle_inputs"] == "21845"
    assert row["evidence"] == "verified" and row["gate"] == "pass"
    assert not list(repo.rglob("*.pyc"))
    assert row["passed"] is (not extra_file)
