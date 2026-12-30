"""Run fixed coding proposals through real delivery and independent verification."""

import pytest

from evals.execution_trace import delivery_cases, exercise


@pytest.mark.e2e
@pytest.mark.parametrize("case,omitted", [
    pytest.param(case, missing, id=case.name if not missing else f"omit-{missing}")
    for case, missing in delivery_cases()
])
def test_delivery_outcome_and_ledger(case, omitted, tmp_path):
    row = exercise(case, tmp_path, omitted=omitted)
    assert row["expected_result"], {k: v for k, v in row.items() if k != "trace"}
    if omitted:
        assert row["gate"] != "pass" and not row["committed"]
    else:
        assert row["gate"] == "pass" and row["committed"]
