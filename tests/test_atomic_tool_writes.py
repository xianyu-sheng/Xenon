"""Transactional and atomic guarantees for Agent file mutation tools."""

from __future__ import annotations

import os
import stat

import pytest

from xenon.engine.context import AgentContext
from xenon.nodes.tool_node import ToolNode
from xenon.utils.atomic_write import atomic_write_text


def test_atomic_write_preserves_mode_and_creates_exact_backup(tmp_path):
    target = tmp_path / "script.sh"
    target.write_text("old\n")
    target.chmod(0o754)

    atomic_write_text(target, "new\n", backup=True)

    assert target.read_text() == "new\n"
    assert (tmp_path / "script.sh.bak").read_text() == "old\n"
    if os.name == "posix":
        assert stat.S_IMODE(target.stat().st_mode) == 0o754
    else:
        # Windows 仅支持只读位，chmod 无法保留 POSIX 权限位（降级为 0o666）。
        assert stat.S_IMODE(target.stat().st_mode) == 0o666


def test_write_file_failure_keeps_original(monkeypatch, tmp_path):
    from xenon.nodes.tool_families import file_mutation

    target = tmp_path / "important.txt"
    target.write_text("original")
    blocked = ToolNode(
        "write", action_type="write_file", file_path=str(target),
        content="replacement\n# Other lines...",
    ).execute(AgentContext())
    assert not blocked["success"] and "edits" in blocked["error"]
    assert target.read_text() == "original"
    monkeypatch.setattr(
        file_mutation,
        "atomic_write_text",
        lambda *args, **kwargs: (_ for _ in ()).throw(OSError("disk full")),
    )

    result = ToolNode(
        "write",
        action_type="write_file",
        file_path=str(target),
        content="replacement",
    ).execute(AgentContext())

    assert result["success"] is False
    assert target.read_text() == "original"


def test_edit_file_is_atomic_and_leaves_backup(tmp_path):
    target = tmp_path / "main.py"
    original = b"# keep\r\nvalue = 'old'\r\n# end\n"
    target.write_bytes(original)

    result = ToolNode(
        "edit",
        action_type="edit_file",
        file_path=str(target),
        old_text="'old'",
        new_text="'new'",
    ).execute(AgentContext())

    assert result["success"] is True
    assert target.read_bytes() == original.replace(b"'old'", b"'new'")
    assert (tmp_path / "main.py.bak").read_bytes() == original


@pytest.mark.parametrize("concurrent", [False, True])
def test_batch_write_rolls_back_existing_and_new_files(monkeypatch, tmp_path, concurrent):
    from xenon.nodes.tool_families import file_mutation

    existing = tmp_path / "a.txt"
    created = tmp_path / "b.txt"
    failing = tmp_path / "c.txt"
    existing.write_text("old-a")
    real_atomic_write = file_mutation.atomic_write_text

    def fail_last(path, content, **kwargs):
        if str(path) == str(failing):
            if concurrent:
                assert created.read_text() == "new-b"
                created.write_text("user save")
            raise OSError("simulated disk failure")
        return real_atomic_write(path, content, **kwargs)

    monkeypatch.setattr(file_mutation, "atomic_write_text", fail_last)
    result = ToolNode(
        "batch",
        action_type="batch_write",
        files=[
            {"path": str(existing), "content": "new-a"},
            {"path": str(created), "content": "new-b"},
            {"path": str(failing), "content": "new-c"},
        ],
    ).execute(AgentContext())

    assert result["success"] is False
    if concurrent:
        assert not result["rolled_back"]
        assert result["conflict_paths"] == [str(created)]
        assert created.read_text() == "user save"
        assert existing.read_text() == 'old-a'
        return
    assert result["rolled_back"] is True
    assert result["success_count"] == 0
    assert existing.read_text() == "old-a"
    assert not created.exists()
    assert not failing.exists()


def test_batch_write_preflight_error_changes_nothing(tmp_path):
    target = tmp_path / "a.txt"
    target.write_text("old")

    result = ToolNode(
        "batch",
        action_type="batch_write",
        files=[
            {"path": str(target), "content": "new"},
            {"content": "missing path"},
        ],
    ).execute(AgentContext())

    assert result["success"] is False
    assert result["success_count"] == 0
    assert target.read_text() == "old"

    from xenon.engine.tool_runtime import ToolRuntime
    from xenon.nodes.tool_executor import ToolExecutor

    executor = ToolExecutor(runtime=ToolRuntime(workspace_root=tmp_path))
    code = tmp_path / "shipping.py"
    old = b"# keep\r\nFEE = 5\r\ndef total(): return FEE\r\n"
    code.write_bytes(old)
    for marker in ("# Other lines...", "# Other content", "// ... existing code ...", "# 其余代码不变", "# 其他代码"):
        files = [
            {"path": target.name, "content": "new"},
            {"path": code.name, "content": "FEE = 7\n" + marker},
        ]
        for batch in (files, files[::-1]):
            rejected = executor.execute(
                "apply_patch", {"files": batch}, AgentContext(), tools={"apply_patch": {}}
            )
            assert not rejected.success and rejected.attempts == 1
            assert not rejected.retryable and "edits" in rejected.error
            assert code.read_bytes() == old and target.read_text() == "old"

    fixed = executor.execute(
        "apply_patch", {"edits": [
            {"file_path": code.name, "old_text": "FEE = 5", "new_text": "FEE = 7"}
        ]}, AgentContext(), tools={"apply_patch": {}},
    )
    assert fixed.success and fixed.attempts == 1
    assert code.read_bytes() == old.replace(b"5", b"7")

    # Adding a heading to an intact document must remain possible.
    updated = executor.execute(
        "apply_patch", {"files": [{"path": target.name, "content": "old\n# Other content"}]},
        AgentContext(), tools={"apply_patch": {}},
    )
    assert updated.success and target.read_text() == "old\n# Other content"

    # Reusing an existing comment or quoting a marker is not an omission.
    code.write_bytes(b"# Other lines...\r\nFEE = 5\r\n")
    complete = '# Other lines...\r\nFEE = 7\r\nnote = "# Other content"\r\n'
    valid = executor.execute(
        "apply_patch", {"files": [{"path": code.name, "content": complete}]},
        AgentContext(), tools={"apply_patch": {}},
    )
    assert valid.success and code.read_bytes() == complete.encode()


def test_batch_edit_supports_ordered_edits_to_same_file(tmp_path):
    target = tmp_path / "a.txt"
    target.write_bytes(b"one two\r\nend\r\n")

    result = ToolNode(
        "batch-edit",
        action_type="batch_edit",
        edits=[
            {"file_path": str(target), "old_text": "one", "new_text": "three"},
            {"file_path": str(target), "old_text": "two", "new_text": "four"},
        ],
    ).execute(AgentContext())

    assert result["success"] is True
    assert result["success_count"] == 2
    assert target.read_bytes() == b"three four\r\nend\r\n"

    result = ToolNode(
        "multiline", action_type="apply_patch",
        edits=[{"file_path": str(target), "old_text": "three four\nend", "new_text": "a\nb"}],
    ).execute(AgentContext())
    assert result["success"] and target.read_bytes() == b"a\r\nb\r\n"


@pytest.mark.parametrize("concurrent", [False, True])
def test_batch_edit_execution_failure_restores_every_file(monkeypatch, tmp_path, concurrent):
    from xenon.nodes.tool_families import file_mutation

    first = tmp_path / "a.txt"
    second = tmp_path / "b.txt"
    first.write_text("old-a")
    second.write_text("old-b")
    real_atomic_write = file_mutation.atomic_write_text

    def fail_second(path, content, **kwargs):
        if str(path) == str(second):
            if concurrent:
                assert first.read_text() == "new-a"
                first.write_text("user save")
            raise OSError("simulated disk failure")
        return real_atomic_write(path, content, **kwargs)

    monkeypatch.setattr(file_mutation, "atomic_write_text", fail_second)
    result = ToolNode(
        "batch-edit",
        action_type="batch_edit",
        edits=[
            {"file_path": str(first), "old_text": "old", "new_text": "new"},
            {"file_path": str(second), "old_text": "old", "new_text": "new"},
        ],
    ).execute(AgentContext())

    assert result["success"] is False
    if concurrent:
        assert not result["rolled_back"]
        assert result["conflict_paths"] == [str(first)]
        assert first.read_text() == "user save"
        assert second.read_text() == 'old-b'
        return
    assert result["rolled_back"] is True
    assert first.read_text() == "old-a"
    assert second.read_text() == "old-b"


class TestNoOpEditDetection:
    """编辑无变化检测（SWE-bench matplotlib-24970 实测）。

    new_text 与 old_text 内容相同（或归一化匹配吞缩进后等价）→ 之前
    edit 报告成功但 git diff 为空 → patch 丢失。现在视为失败让补救接管。
    """

    def test_identical_new_text_rejected(self, tmp_path):
        from xenon.nodes.tool_node import ToolNode as FileMutationTools

        target = tmp_path / "a.py"
        target.write_text("        value = 1\n", encoding="utf-8")
        tool = FileMutationTools(
            "e1",
            action_type="edit_file",
            file_path=str(target),
            old_text="value = 1",
            new_text="value = 1",
        )
        result = tool._edit_file(AgentContext())
        assert result["success"] is False
        assert "未产生任何变化" in result["error"]
        assert target.read_text(encoding="utf-8") == "        value = 1\n"

    def test_real_change_still_passes(self, tmp_path):
        from xenon.nodes.tool_node import ToolNode as FileMutationTools

        target = tmp_path / "a.py"
        target.write_text("value = 1\n", encoding="utf-8")
        tool = FileMutationTools(
            "e1",
            action_type="edit_file",
            file_path=str(target),
            old_text="value = 1",
            new_text="value = 2",
        )
        result = tool._edit_file(AgentContext())
        assert result["success"] is True
        assert target.read_text(encoding="utf-8") == "value = 2\n"


def test_failed_unlink_records_surviving_creation(monkeypatch, tmp_path):
    from pathlib import Path

    target = tmp_path / "new"
    unlink = Path.unlink

    def keep_target(path, **kwargs):
        if path == target:
            raise PermissionError("busy")
        return unlink(path, **kwargs)

    monkeypatch.setattr(Path, "unlink", keep_target)
    monkeypatch.setattr(ToolNode, "_verify_write", lambda *_: "bad")
    result = ToolNode(
        "write", action_type="write_file", file_path=str(target), content="new"
    ).execute(AgentContext())
    assert target.read_text() == "new"
    assert not result["success"] and not result["rolled_back"]
    assert result["changed_paths"] == result["created_paths"] == [str(target)]


def test_restore_error_does_not_prove_a_change(tmp_path, monkeypatch):
    from xenon.nodes.tool_families import file_mutation

    target = tmp_path / "same"
    target.write_text("old")
    node = ToolNode("write", action_type="write_file")
    snapshots = {target: node._snapshot_path(target)}

    def fail(*args, **kwargs):
        raise OSError("disk error")

    monkeypatch.setattr(file_mutation, "atomic_write_bytes", fail)
    result = node._rollback_paths({target: b"old"}, snapshots)
    assert not result["rolled_back"] and result["changed"] is False
    assert not result["changed_paths"]

    monkeypatch.setattr(ToolNode, "_snapshot_path", fail)
    result = node._rollback_paths({target: b"old"}, snapshots)
    assert result["unverified_paths"] == [str(target)]
    assert not result["changed_paths"] and "changed" not in result

def test_edit_checks_snapshot_inside_publication(tmp_path, monkeypatch):
    from xenon.nodes.tool_families import file_mutation

    target = tmp_path / "shipping.py"
    original = "fee = 8\nlimit = 200\n"
    target.write_text(original)
    tool = ToolNode("edit", action_type="edit_file", file_path=str(target),
                    old_text="fee = 8", new_text="fee = 0")
    assert tool.execute(AgentContext())["success"]
    assert target.read_text() == original.replace("8", "0")

    publish = file_mutation.atomic_write_text
    for saved in ("fee = 8\nlimit = 300\n", "fee = 4\nlimit = 200\n"):
        target.write_text(original)

        def save_before_publish(path, *args, saved=saved, **kwargs):
            path.write_text(saved)
            return publish(path, *args, **kwargs)

        monkeypatch.setattr(file_mutation, "atomic_write_text", save_before_publish)
        result = tool.execute(AgentContext())
        assert not result["success"] and "冲突" in result["error"]
        assert target.read_text() == saved
