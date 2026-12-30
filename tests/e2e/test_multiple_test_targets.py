"""A multi-file verification step must check each planned selector."""

from dataclasses import replace

import pytest

from evals import execution_trace as trace


@pytest.mark.e2e
@pytest.mark.parametrize("attempt", ["all", "omit", "failing"])
def test_delivery_requires_both_planned_test_files(tmp_path, monkeypatch, attempt):
    original = trace.bench.CASES["fix_bug"]
    second = "other suite/test_more.py"
    test_bytes = {}

    def setup(repo):
        original.setup(repo)
        extra = repo / second
        extra.parent.mkdir()
        body = "assert add(4, 5) == " + ("8" if attempt == "failing" else "9")
        extra.write_text("from math_utils import add\n\ndef test_more():\n    " + body + "\n")
        for path in ("test_math_utils.py", second):
            test_bytes[path] = (repo / path).read_bytes()

    case = replace(original, setup=setup)
    original_plan = trace.plan

    def plan(case):
        proposal = original_plan(case)
        proposal["steps"][-1]["params"]["test_paths"] = ["test_math_utils.py", second]
        proposal["steps"][-1]["expects"] = []
        if attempt == "omit":
            proposal["steps"][-1]["params"]["test_paths"] = ["test_math_utils.py"]
            proposal["steps"][-1]["expects"] = [
                {"id": "second", "kind": "test_passed", "target": second},
            ]
        return proposal

    monkeypatch.setattr(trace, "plan", plan)
    row = trace.exercise(case, tmp_path)
    repo = tmp_path / "fix_bug"
    assert all((repo / p).read_bytes() == data for p, data in test_bytes.items())
    if attempt == "all":
        assert row["expected_result"], row
        assert row["committed"] and row["gate"] == "pass"
    else:
        assert not row["external_check"] and not row["committed"]
        assert not row["answer_verified"]
        assert any(kind == "test_passed" and target == second for _, kind, target in row["gaps"])
