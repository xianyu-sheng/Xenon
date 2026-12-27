"""Tests for the legacy ToolExecutor -> ToolReceipt adapter."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest

from tests.catalog.fakes import FakeExecutor, Services
from xenon.catalog.gateway import LegacyToolGateway
from xenon.catalog.specs import CORE_SPECS, LEGACY_SPECS
from xenon.kernel.contracts import (
    EffectKind,
    FsWrite,
    ReadFact,
    ReceiptStatus,
    SearchFact,
    TestRun,
    ToolCall,
    VcsCommit,
)
from xenon.nodes.tool_executor import ToolExecutor


def _local(tmp_path: Path) -> LegacyToolGateway:
    return LegacyToolGateway(specs=CORE_SPECS + LEGACY_SPECS, workspace=tmp_path)


def _gateway(
    tmp_path: Path, raw: dict[str, Any], *, error: str | None = None
) -> LegacyToolGateway:
    return LegacyToolGateway(
        executor=FakeExecutor(raw, error=error),
        specs=CORE_SPECS + LEGACY_SPECS,
        workspace=tmp_path,
    )


def test_the_gateway_honours_a_runtime_minted_call_id(tmp_path: Path) -> None:
    """The receipt must carry the id ``tool_started`` already recorded."""

    (tmp_path / "x.txt").write_text("x")
    gateway = _local(tmp_path)
    call = ToolCall(
        spec_name="read",
        params={"file_path": str(tmp_path / "x.txt")},
        call_id="call-abc",
    )

    receipt = gateway.execute(call, Services(workspace=str(tmp_path)))

    assert receipt.status is ReceiptStatus.OK
    assert receipt.call_id == "call-abc"


def test_apply_patch_becomes_fs_write_with_created_path(tmp_path: Path) -> None:
    gateway = _gateway(
        tmp_path,
        {"success": True, "changed": True, "changed_paths": ["a.py"]},
    )
    receipt = gateway.execute(
        ToolCall(
            spec_name="apply_patch",
            params={"files": [{"path": "a.py", "content": "x"}]},
        ),
        Services(workspace=str(tmp_path)),
    )
    assert receipt.status is ReceiptStatus.OK
    write = receipt.effects[0]
    assert isinstance(write, FsWrite)
    assert write.paths == ("a.py",)
    assert write.changed is True
    assert write.created_paths == ("a.py",)
    assert receipt.declared_effects == (EffectKind.FS_WRITE,)
    assert EffectKind.FS_WRITE in receipt.observed_effects


def test_local_write_records_creation_then_noop(tmp_path: Path) -> None:
    gateway = _local(tmp_path)
    services = Services(str(tmp_path))
    target = tmp_path / "a.py"
    call = ToolCall(
        spec_name="apply_patch", params={"files": [{"path": "a.py", "content": "x"}]}
    )
    first = gateway.execute(call, services)
    assert first.status is ReceiptStatus.OK
    assert target.read_bytes() == b"x"
    (write,) = first.effects
    assert isinstance(write, FsWrite) and write.changed
    assert write.created_paths == (str(target),)
    assert write.hashes[str(target)] == hashlib.sha256(b"x").hexdigest()

    second = gateway.execute(call, services)
    assert second.status is ReceiptStatus.OK
    (noop,) = second.effects
    assert isinstance(noop, FsWrite) and not noop.changed and not noop.created_paths


def test_missing_content_cancels_the_batch_but_empty_string_is_a_write(tmp_path: Path):
    gateway = _local(tmp_path)
    services = Services(str(tmp_path))
    target = tmp_path / "existing.py"
    target.write_text("original")
    files = [{"path": "new.py", "content": "x"}, {"path": target.name}]
    rejected = gateway.execute(
        ToolCall(spec_name="apply_patch", params={"files": files}), services
    )
    assert rejected.status is ReceiptStatus.FAILED
    assert target.read_text() == "original" and not (tmp_path / "new.py").exists()
    assert EffectKind.FS_WRITE not in rejected.observed_effects

    assert not rejected.preflight_failures  # missing content failed before path validation
    duplicate = gateway.execute(
        ToolCall(spec_name="apply_patch", params={"files": [files[0], files[0]]}), services
    )
    assert duplicate.preflight_failures == ("new.py",)
    assert not (tmp_path / "new.py").exists()

    cleared = gateway.execute(
        ToolCall(
            spec_name="apply_patch",
            params={"files": [{"path": target.name, "content": ""}]},
        ),
        services,
    )
    assert cleared.status is ReceiptStatus.OK and target.read_bytes() == b""
    assert EffectKind.FS_WRITE in cleared.observed_effects


def test_batch_edit_requires_an_explicit_replacement(tmp_path: Path):
    gateway = _local(tmp_path)
    services = Services(str(tmp_path))
    target = tmp_path / "a.py"
    target.write_text("keep me")
    edit = {"file_path": target.name, "old_text": " me"}
    rejected = gateway.execute(
        ToolCall(spec_name="apply_patch", params={"edits": [edit]}), services
    )
    assert rejected.status is ReceiptStatus.FAILED and target.read_text() == "keep me"
    assert EffectKind.FS_WRITE not in rejected.observed_effects

    deleted = gateway.execute(
        ToolCall(spec_name="apply_patch", params={"edits": [dict(edit, new_text="")]}),
        services,
    )
    assert deleted.status is ReceiptStatus.OK and target.read_text() == "keep"


def test_failed_edit_cannot_create_a_file_fact(tmp_path: Path):
    from xenon.kernel.loop_signals import StuckDetector
    from xenon.ledger.events import receipt_from_payload, receipt_to_payload

    edit = {"file_path": "missing.py", "old_text": "x", "new_text": "y"}
    receipt = _local(tmp_path).execute(
        ToolCall(spec_name="apply_patch", params={"edits": [edit]}),
        Services(str(tmp_path)),
    )
    assert receipt.status is ReceiptStatus.FAILED
    assert "missing.py" in receipt.observation and "文件不存在" in receipt.observation
    assert not (tmp_path / "missing.py").exists()
    detector = StuckDetector(max_same_failure=1)
    assert detector.observe(receipt) is None
    saved = receipt_from_payload(receipt_to_payload(receipt))
    assert EffectKind.FS_WRITE in receipt.declared_effects
    assert EffectKind.FS_WRITE not in receipt.observed_effects

    # Real runtime without a result store: point to the bad edit even
    # when the preceding valid edits were all cancelled.
    target = tmp_path / "calc.py"
    target.write_text("a = 1\nprivate_marker = 42\n")
    (tmp_path / "other.py").write_text("a = 1\n")
    valid = {"file_path": "other.py", "old_text": "a = 1", "new_text": "a = 2"}
    wrong = dict(valid, file_path="calc.py", old_text="a = 3")
    receipt = _local(tmp_path).execute(
        ToolCall(spec_name="apply_patch", params={"edits": [valid, wrong]}),
        Services(str(tmp_path)),
    )
    assert receipt.status is ReceiptStatus.FAILED
    assert target.read_text() == "a = 1\nprivate_marker = 42\n"
    assert (tmp_path / "other.py").read_text() == "a = 1\n"
    assert detector.observe(receipt) is None
    assert detector.observe(saved).kind == "repeated_failure"
    assert receipt.preflight_failures == ("calc.py",)
    assert saved.preflight_failures == ("missing.py",)
    legacy = receipt_to_payload(saved)
    legacy.pop("preflight_failures")
    assert receipt_from_payload(legacy).preflight_failures == ()
    same_file = _local(tmp_path).execute(
        ToolCall(spec_name="apply_patch", params={"edits": [dict(valid, file_path="calc.py"), wrong]}),
        Services(str(tmp_path)),
    )
    assert same_file.status is ReceiptStatus.FAILED
    assert target.read_text() == "a = 1\nprivate_marker = 42\n"
    assert detector.observe(same_file).kind == "repeated_failure"
    assert "第 1 项" in receipt.observation and "calc.py" in receipt.observation
    assert "未找到匹配文本" in receipt.observation
    assert "第 0 项" not in receipt.observation
    assert "tool_result_read" not in receipt.observation
    assert "private_marker" not in receipt.observation
    assert receipt.error == "批量编辑预检失败，未修改任何文件"
    assert EffectKind.FS_WRITE not in receipt.observed_effects


def test_partial_failure_preserves_only_explicit_changes(tmp_path: Path):
    gateway = _gateway(tmp_path, {"success": False, "changed_paths": ["a.py"]})
    files = [{"path": name, "content": "x"} for name in ("a.py", "b.py")]
    receipt = gateway.execute(
        ToolCall(spec_name="apply_patch", params={"files": files}),
        Services(str(tmp_path)),
    )
    assert receipt.status is ReceiptStatus.FAILED
    (write,) = receipt.effects
    assert isinstance(write, FsWrite) and write.paths == ("a.py",)
    assert not write.created_paths


def test_bash_pytest_becomes_test_run_with_real_target(tmp_path: Path) -> None:
    gateway = _gateway(
        tmp_path,
        {
            "success": True,
            "command": "python -m pytest tests/test_calc.py -q",
            "tests_run": 2,
            "tests_passed": 2,
            "tests_failed": 0,
            "tests_errors": 0,
            "exit_code": 0,
        },
    )
    receipt = gateway.execute(
        ToolCall(
            spec_name="bash",
            params={"command": "python -m pytest tests/test_calc.py -q"},
        ),
        Services(workspace=str(tmp_path)),
    )
    runs = [item for item in receipt.effects if isinstance(item, TestRun)]
    assert len(runs) == 1
    assert runs[0].target == "tests/test_calc.py"
    assert runs[0].tests_run == 2
    assert runs[0].passed == 2


def test_bash_git_commit_becomes_vcs_commit(tmp_path: Path) -> None:
    gateway = _gateway(
        tmp_path,
        {
            "success": True,
            "command": "git commit -m fix",
            "stdout": "[main abc1234] fix",
            "committed_paths": ["a.py"],
        },
    )
    receipt = gateway.execute(
        ToolCall(spec_name="bash", params={"command": "git commit -m fix"}),
        Services(workspace=str(tmp_path)),
    )
    commits = [item for item in receipt.effects if isinstance(item, VcsCommit)]
    assert len(commits) == 1
    assert commits[0].sha == "abc1234"
    assert commits[0].files == ("a.py",)


def test_git_status_is_not_a_commit(tmp_path: Path) -> None:
    gateway = _gateway(
        tmp_path,
        {"success": True, "command": "git status --short", "stdout": ""},
    )
    receipt = gateway.execute(
        ToolCall(spec_name="bash", params={"command": "git status --short"}),
        Services(workspace=str(tmp_path)),
    )
    assert not [item for item in receipt.effects if isinstance(item, VcsCommit)]


def test_read_becomes_read_fact_with_content_hash(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("hello")
    gateway = _local(tmp_path)
    receipt = gateway.execute(
        ToolCall(spec_name="read", params={"file_path": "a.py"}),
        Services(workspace=str(tmp_path)),
    )
    reads = [item for item in receipt.effects if isinstance(item, ReadFact)]
    assert len(reads) == 1
    assert Path(reads[0].path) == tmp_path / "a.py"
    assert reads[0].content_hash == hashlib.sha256(b"hello").hexdigest()
    assert reads[0].content == "hello"


def test_executor_exception_becomes_a_failed_receipt(tmp_path: Path) -> None:
    gateway = _gateway(tmp_path, {}, error="boom")
    receipt = gateway.execute(
        ToolCall(spec_name="read", params={"file_path": "a.py"}),
        Services(workspace=str(tmp_path)),
    )
    assert receipt.status is ReceiptStatus.FAILED
    assert "boom" in receipt.error


def test_legacy_run_tests_receipt_uses_structured_target(tmp_path: Path) -> None:
    gateway = _gateway(
        tmp_path,
        {
            "success": True,
            "tests_run": 1,
            "tests_passed": 1,
            "exit_code": 0,
            "test_paths": ["tests/test_a.py"],
        },
    )
    receipt = gateway.execute(
        ToolCall(
            spec_name="run_tests",
            params={"test_paths": ["tests/test_a.py"]},
        ),
        Services(workspace=str(tmp_path)),
    )
    run = [item for item in receipt.effects if isinstance(item, TestRun)][0]
    assert run.target == "tests/test_a.py"


def test_injected_runtime_wins_over_the_host_default(tmp_path: Path) -> None:
    """An eval sandbox must be able to say *where* tools run."""

    executor = ToolExecutor()
    injected = object()

    LegacyToolGateway(
        executor=executor,
        workspace=tmp_path,
        runtime=injected,
    )

    assert executor.runtime is injected, "注入的 runtime 必须覆盖宿主默认"


def test_gateway_without_injection_binds_a_host_runtime(tmp_path: Path) -> None:
    executor = ToolExecutor()
    LegacyToolGateway(executor=executor, workspace=tmp_path)

    assert executor.runtime is not None
    assert getattr(executor.runtime, "workspace_root", None) == tmp_path.resolve()


def test_search_results_become_a_typed_fact(tmp_path: Path) -> None:
    """#432: a search that ran must receipt what it found, not just ``ok``.

    The receipt is the only thing the next step reads; a match list that lives
    only in the panel leaves "how many matches, in which files" unanswerable.
    """

    gateway = _gateway(
        tmp_path,
        {
            "success": True,
            "action_type": "search_files",
            "pattern": "mcpServers",
            "path": str(tmp_path),
            "matches": [
                {"file": "a.json", "line": 3, "content": '"mcpServers": {}'},
                {"file": "b.json", "line": 7, "content": '"mcpServers": {}'},
            ],
            "match_count": 9,
            "returned_count": 2,
            "files_scanned": 12,
            "truncated": True,
            "next_cursor": "2",
        },
    )

    receipt = gateway.execute(
        ToolCall(spec_name="search", params={"pattern": "mcpServers"}),
        Services(workspace=str(tmp_path)),
    )

    assert receipt.status is ReceiptStatus.OK
    facts = [item for item in receipt.effects if isinstance(item, SearchFact)]
    assert len(facts) == 1
    fact = facts[0]
    assert fact.query == "mcpServers"
    assert fact.count == 9, "全量命中数必须进回执，而不是只留本页条数"
    assert [hit["file"] for hit in fact.matches] == ["a.json", "b.json"]
    assert fact.truncated is True
    assert fact.scanned == 12
    assert receipt.declared_effects == (EffectKind.SEARCH,)
    assert receipt.observed_effects == (EffectKind.SEARCH,)


def test_search_fact_survives_the_ledger_payload(tmp_path: Path) -> None:
    from xenon.ledger.events import effect_from_payload, effect_to_payload

    (tmp_path / "a.json").write_text("hit")
    gateway = _local(tmp_path)
    receipt = gateway.execute(
        ToolCall(spec_name="search", params={"pattern": "hit"}),
        Services(workspace=str(tmp_path)),
    )
    fact = next(item for item in receipt.effects if isinstance(item, SearchFact))

    restored = effect_from_payload(effect_to_payload(fact))

    assert fact.count == 1 and fact.matches[0]["content"] == "hit"
    assert restored == fact


def test_search_without_a_pattern_is_a_listing_fact(tmp_path: Path) -> None:
    """``search`` degrades to a directory listing; the count still matters."""

    for name in ("a.py", "b.py"):
        (tmp_path / name).touch()
    gateway = _local(tmp_path)
    receipt = gateway.execute(
        ToolCall(spec_name="search", params={"path": "."}),
        Services(workspace=str(tmp_path)),
    )

    fact = next(item for item in receipt.effects if isinstance(item, SearchFact))
    assert fact.count == 2
    assert [Path(hit["file"]) for hit in fact.matches] == [
        tmp_path / "a.py",
        tmp_path / "b.py",
    ]
    assert "listing" in fact.note


def test_a_search_that_found_nothing_still_receipts_a_zero(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("hello")
    gateway = _local(tmp_path)
    receipt = gateway.execute(
        ToolCall(spec_name="search", params={"pattern": "nope"}),
        Services(workspace=str(tmp_path)),
    )

    fact = next(item for item in receipt.effects if isinstance(item, SearchFact))
    assert fact.count == 0
    assert fact.matches == ()
    assert receipt.observed_effects == (EffectKind.SEARCH,)


def test_search_fact_bounds_hits_and_normalizes_strings(tmp_path: Path) -> None:
    """A broad pattern cannot fill a ledger event, and hits are never bare strings."""

    long_line = "x" * 500
    gateway = _gateway(
        tmp_path,
        {
            "success": True,
            "matches": ["bare.py"]
            + [
                {"file": f"f{index}.py", "line": index + 1, "content": long_line}
                for index in range(60)
            ],
            "match_count": 61,
        },
    )
    receipt = gateway.execute(
        ToolCall(spec_name="search", params={"pattern": "x"}),
        Services(workspace=str(tmp_path)),
    )

    fact = next(item for item in receipt.effects if isinstance(item, SearchFact))
    assert len(fact.matches) == 50, "回执保留的命中必须有上限"
    assert fact.count == 61, "上限只作用在保留条数，不作用在全量计数"
    assert fact.matches[0] == {"file": "bare.py"}
    assert len(fact.matches[1]["content"]) == 300


def test_search_note_carries_every_caveat_the_tool_reported(
    tmp_path: Path,
) -> None:
    gateway = _gateway(
        tmp_path,
        {
            "success": True,
            "matches": [{"file": "a.py", "line": 1, "content": "x"}],
            "match_count": 900,
            "files_scanned": 2000,
            "scan_truncated": True,
            "skipped_large": 3,
            "next_cursor": "1",
        },
    )
    receipt = gateway.execute(
        ToolCall(spec_name="search", params={"pattern": "x"}),
        Services(workspace=str(tmp_path)),
    )

    fact = next(item for item in receipt.effects if isinstance(item, SearchFact))
    assert fact.truncated is True
    assert "stopped early" in fact.note
    assert "3 file(s) above the size limit" in fact.note
    assert "more matches exist" in fact.note


def test_returncode_only_cannot_turn_a_failing_test_into_passing_evidence(tmp_path):
    from xenon.kernel.contracts import (
        Claim,
        Opaque,
        PropositionKind,
        ResolutionStatus,
        VerdictStatus,
    )
    from xenon.kernel.controller import VerificationController
    from xenon.ledger.store import Ledger

    # Some adapters report successful dispatch separately from process status.
    gateway = _gateway(
        tmp_path, dict(success=True, returncode="2", tests_run=1, tests_passed=1)
    )
    receipt = gateway.execute(
        ToolCall(spec_name="bash", params={"command": "pytest -q"}),
        Services(str(tmp_path)),
    )
    test, command = receipt.effects
    assert isinstance(test, TestRun) and isinstance(command, Opaque)
    assert test.exit_code == command.exit_code == receipt.exit_code == 2
    controller = VerificationController()
    assert controller.reconcile(None, receipt).status is VerdictStatus.VIOLATED
    ledger = Ledger.in_memory("t1")
    ledger.append_receipt(receipt)
    claim = Claim(id="pass", kind=PropositionKind.TEST_PASSED, target=test.target)
    assert controller.resolve(claim, ledger).status is ResolutionStatus.UNRESOLVED
    assert ledger.verify().valid


@pytest.mark.parametrize("kind", ["files", "edits"])
def test_failed_rollback_only_reports_residual_changes(tmp_path, monkeypatch, kind):
    from xenon.nodes.tool_families import file_mutation

    left, restored = tmp_path / "a", tmp_path / "b"
    for path in (left, restored):
        path.write_text("old")
    restore = file_mutation.atomic_write_bytes

    def fail_first(path, *args, **kwargs):
        if path == left:
            raise OSError("restore failed")
        return restore(path, *args, **kwargs)

    monkeypatch.setattr(file_mutation, "atomic_write_bytes", fail_first)
    monkeypatch.setattr(
        file_mutation.FileMutationToolsMixin,
        "_verify_write",
        lambda self, path, *_: "bad" if path == restored else None,
    )
    items = [
        {"path": path.name, "content": "new"}
        if kind == "files"
        else {"file_path": path.name, "old_text": "old", "new_text": "new"}
        for path in (left, restored)
    ]
    receipt = _local(tmp_path).execute(
        ToolCall(spec_name="apply_patch", params={kind: items}),
        Services(workspace=str(tmp_path)),
    )
    assert receipt.status is ReceiptStatus.FAILED
    assert restored.read_text() == "old"
    assert left.read_text() == "new"
    (write,) = receipt.effects
    assert isinstance(write, FsWrite)
    assert write.paths == (str(left),)
    assert write.hashes == {str(left): hashlib.sha256(b"new").hexdigest()}
    assert not write.created_paths

    from xenon.kernel.contracts import Claim, PropositionKind, ResolutionStatus
    from xenon.kernel.controller import ClaimResolver
    from xenon.ledger.events import EventKind, EventSource, receipt_event_payload
    from xenon.ledger.store import Ledger
    from xenon.report import build_report, redact, render_comment, render_markdown

    path = tmp_path / "ledger.jsonl"
    ledger = Ledger(path, "t1")
    ledger.append(
        EventKind.TASK_STARTED, EventSource.RUNTIME, {"workspace": str(tmp_path)}
    )
    ledger.append(
        EventKind.TOOL_RECEIPT, EventSource.RUNTIME, receipt_event_payload(receipt)
    )
    claim = Claim("change", PropositionKind.FILE_CHANGED, str(left))
    assert (
        ClaimResolver().resolve(claim, Ledger.open(path)).status
        is ResolutionStatus.UNRESOLVED
    )
    report = build_report(path)
    delivery = report["delivery"]
    assert not report["status"]["answer_verified"]
    assert not delivery["verified_paths"]
    assert delivery["receipt_paths"] == [redact(str(left))]
    assert delivery["failed_file_effects"] == [
        redact(
            {
                "call_id": receipt.call_id,
                "receipt_id": receipt.receipt_id,
                "status": "failed",
                "type": "fs_write",
                "path": str(left),
                "sha256": write.hashes[str(left)],
            }
        )
    ]
    assert redact(str(left)) in render_markdown(report)
    assert redact(str(left)) in render_comment(report)

    for content in ("new", "fixed", "fixed"):
        retry = _local(tmp_path).execute(
            ToolCall(
                spec_name="apply_patch",
                params={"files": [{"path": "a", "content": content}]},
            ),
            Services(workspace=str(tmp_path)),
        )
        assert retry.status is ReceiptStatus.OK
        ledger.append_receipt(retry)
    report = build_report(path)
    assert report["delivery"]["receipt_paths"] == [redact(str(left))]
    (failure,) = report["delivery"]["failed_file_effects"]
    assert [(item["changed"], item["relation"]) for item in failure["followups"]] == [
        (False, "same_content"),
        (True, "different_content"),
        (False, "different_content"),
    ]
    assert failure["followups"][-1]["call_id"] == retry.call_id
    assert "different_content" in render_markdown(report)
    assert not report["delivery"]["verified_paths"]
    assert not report["status"]["answer_verified"]
