"""Offline per-receipt pytest evidence (#559)."""
import json
import subprocess
import sys
from pathlib import Path

from tests.catalog.fakes import Services
from tests.platform_utils import git, init_git
from xenon.catalog.gateway import LegacyToolGateway
from xenon.catalog.specs import CORE_SPECS, LEGACY_SPECS
from xenon.kernel.contracts import ReceiptStatus, TestRun, ToolCall, ToolReceipt
from xenon.ledger import (
    Ledger,
    read_events,
)
from xenon.ledger.case_history import case_history


def run(root, *args):
    return LegacyToolGateway(specs=CORE_SPECS + LEGACY_SPECS, workspace=root).execute(
        ToolCall(spec_name="run_tests", params={
            "test_paths": ["test_cart.py"], "test_framework": "pytest", "test_args": list(args),
        }), Services(workspace=str(root)),
    )


def test_same_totals_different_nodes_and_legacy(tmp_path: Path):
    path = tmp_path / "task.jsonl"
    ledger = Ledger.open(path, task_id="t1")
    target = "tests/test_shipping.py::test_shipping_199"
    common = tuple((f"test_a.py::test_{i}", "passed") for i in range(99))
    for key, cases in (("one", common + ((target, "passed"),)),
                       ("two", common + (("other/test_shipping.py::test_shipping_199", "passed"),)),
                       ("legacy", ())):
        effect = TestRun(target="", tests_run=100, passed=100, cases=cases,
                         case_coverage="complete" if cases else "unavailable")
        ledger.append_receipt(ToolReceipt(key, key, "t1", "run_tests", ReceiptStatus.OK, effects=(effect,)))
    events = read_events(path)
    rows = case_history(events, node_id=target)
    assert [row["outcome"] for row in rows] == ["passed", "not_recorded", "unknown"]
    assert [row["passed"] for row in rows] == [100] * 3
    assert len(case_history(events, receipt_id="one")[0]["cases"]) == 100
    assert case_history(events, receipt_id="absent") == []


def test_real_retry_preserves_first_attempt(tmp_path: Path):
    path = tmp_path / "task.jsonl"
    source = tmp_path / "test_cart.py"
    source.write_text("import pytest\n@pytest.mark.parametrize('n',[199,200])\n"
                      "def test_shipping(n): assert n == 200\n"
                      "def test_skip(): pytest.skip()\n"
                      "@pytest.fixture\ndef broken(): raise ValueError()\n"
                      "def test_error(broken): pass\n", encoding="utf-8")
    init_git(tmp_path)
    git(tmp_path, "add", source.name)
    git(tmp_path, "commit", "-qm", "fixture")
    ledger = Ledger.open(path, task_id="t1")
    first = run(tmp_path, "-q")
    ledger.append_receipt(first)
    source.write_text(source.read_text().replace("== 200", "<= 200"), encoding="utf-8")
    ledger.append_receipt(run(tmp_path, "-q", "-k", "shipping"))
    events = read_events(path)
    rows = case_history(events, node_id="test_cart.py::test_shipping[199]")
    assert [row["outcome"] for row in rows] == ["failed", "passed"]
    assert rows[0]["revision"] == git(tmp_path, "rev-parse", "HEAD").stdout.strip()
    assert rows[1]["revision"].endswith("-dirty")
    assert rows[0]["receipt_id"] == first.receipt_id != rows[1]["receipt_id"]
    assert rows[0]["task_id"] == "t1"
    cli = subprocess.run(
        [sys.executable, "-m", "xenon", "replay", str(path), "--test-cases",
         "--receipt-id", first.receipt_id, "--node-id", "test_cart.py::test_shipping[199]"],
        text=True, capture_output=True, check=True, timeout=30,
    )
    assert json.loads(cli.stdout) == rows[:1]
    assert case_history(events, node_id="test_cart.py::test_error")[0]["outcome"] == "error"
    assert case_history(events, node_id="test_cart.py::test_skip")[0]["outcome"] == "skipped"
    assert case_history(events, node_id="test_cart.py::test_shipping")[0]["outcome"] == "not_recorded"


def test_stop_after_failure_keeps_unexecuted_nodes(tmp_path):
    (tmp_path / "test_cart.py").write_text("def test_a(): assert False\ndef test_b(): pass\n")
    result = run(tmp_path, "-x")
    effect = next(e for e in result.effects if isinstance(e, TestRun))
    assert dict(effect.cases) == {"test_cart.py::test_a": "failed", "test_cart.py::test_b": "not_run"}


def test_truncated_run_does_not_claim_absence(tmp_path):
    (tmp_path / "test_cart.py").write_text(
        "import pytest\n@pytest.mark.parametrize('n', [1,2], ids=['short','z'*1024])\n"
        "def test_id(n): pass\n"
    )
    ledger = Ledger.in_memory("t1")
    ledger.append_receipt(run(tmp_path, "-q"))
    row = case_history(ledger.read(), node_id="test_cart.py::test_id[short]")[0]
    assert (row["passed"], row["case_coverage"], row["outcome"]) == (2, "partial", "passed")
    assert case_history(ledger.read(), node_id="missing")[0]["outcome"] == "unknown"


def test_collect_only_does_not_record_pass(tmp_path):
    (tmp_path / "test_cart.py").write_text("def test_a(): pass\n")
    effect = next(e for e in run(tmp_path, "--collect-only").effects if isinstance(e, TestRun))
    assert effect.cases == (("test_cart.py::test_a", "not_run"),)


def test_missing_or_broken_sidecar_is_not_evidence(tmp_path):
    from xenon.nodes.tool_families.test_tools import _read_case_report

    path = tmp_path / "cases.json"
    assert _read_case_report(path) == {}
    for data in ('{"cases":', '{"cases":[["t","forged"]]}', '{"cases":[5]}'):
        path.write_text(data)
        assert _read_case_report(path) == {}


def test_file_run_can_confirm_the_requested_node_but_not_its_neighbour(tmp_path):
    from xenon.kernel.contracts import Claim, ClaimSource, PropositionKind
    from xenon.kernel.controller import ClaimResolver

    path = tmp_path / "test_cart.py"
    path.write_text("def test_threshold(): pass\ndef test_free(): pass\n")
    ledger = Ledger.in_memory("t1")
    ledger.append_receipt(run(tmp_path, "-q"))

    def status(target):
        claim = Claim(id="test", kind=PropositionKind.TEST_PASSED,
                      target=target, source=ClaimSource.LLM)
        return ClaimResolver().resolve(claim, ledger).status.value

    assert status("test_cart.py::test_threshold") == "bound"
    assert status("test_cart.py::test_threshold_other") == "unresolved"
    assert status("test_cart.py") == "bound"
    # A second full run with identical totals no longer contains this node.
    path.write_text("def test_new(): pass\ndef test_free(): pass\n")
    ledger.append_receipt(run(tmp_path, "-q"))
    assert status("test_cart.py::test_threshold") == "unresolved"
    assert status("test_cart.py::test_new") == "bound"
    path.write_text("def test_threshold(): assert False\ndef test_free(): pass\n")
    ledger.append_receipt(run(tmp_path, "-q"))
    assert status("test_cart.py::test_threshold") == "unresolved"
