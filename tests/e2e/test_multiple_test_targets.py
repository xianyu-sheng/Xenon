"""A multi-file verification step must check each planned selector."""

from dataclasses import replace

import pytest

from evals import execution_trace as trace


@pytest.mark.e2e
@pytest.mark.parametrize("scope,attempt", [
    (scope, attempt) for scope in ("file", "directory", "node")
    for attempt in ("all", "omit", "failing")
] + [("directory", "narrow")])
def test_delivery_requires_both_planned_test_files(tmp_path, monkeypatch, attempt, scope):
    original = trace.bench.CASES["fix_bug"]
    second = "other suite/test_more.py"
    target = {"file": second, "directory": "other suite",
              "node": second + "::test_more[a,b]"}[scope]
    test_bytes = {}

    def setup(repo):
        original.setup(repo)
        extra = repo / second
        extra.parent.mkdir()
        body = "assert add(*pair) == " + ("8" if attempt == "failing" else "9")
        extra.write_text(
            "import pytest\nfrom math_utils import add\n"
            "@pytest.mark.parametrize('pair', [(4, 5)], ids=['a,b'])\n"
            "def test_more(pair):\n    " + body + "\n"
        )
        for path in ("test_math_utils.py", second):
            test_bytes[path] = (repo / path).read_bytes()

    case = replace(
        original, setup=setup,
        objective=original.objective + ' Also run pytest "' + target + '".',
    )
    original_plan = trace.plan

    def plan(case):
        proposal = original_plan(case)
        proposal["steps"][-1]["params"]["test_paths"] = ["test_math_utils.py", target]
        proposal["steps"][-1]["expects"] = []
        if attempt == "narrow":
            proposal["steps"][-1]["params"]["test_paths"] = ["test_math_utils.py", second]
        if attempt == "omit":
            proposal["steps"][-1]["params"]["test_paths"] = ["test_math_utils.py"]
            proposal["steps"][-1]["expects"] = [
                {"id": "second", "kind": "test_passed", "target": target},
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
        assert any(kind == "test_passed" and path == target for _, kind, path in row["gaps"])
