"""Windows cmd-style cd must work in the PowerShell command host."""

from __future__ import annotations

from xenon.nodes.tool_node import normalize_windows_cd


def test_cd_switch_is_removed() -> None:
    assert (
        normalize_windows_cd("cd /d D:/repo; python x.py") == "cd D:/repo; python x.py"
    )


def test_other_cd_text_is_untouched() -> None:
    assert normalize_windows_cd("echo /d; cd repo") == "echo /d; cd repo"


def test_windows_cmdlet_outcome(tmp_path):
    import sys

    import pytest

    from xenon.engine.context import AgentContext
    from xenon.nodes.tool_node import ToolNode

    if sys.platform != "win32":
        pytest.skip("requires the Windows PowerShell command host")
    for name, expected in (("missing-xenon-file", False), (".", True)):
        node = ToolNode(
            "probe", action_type="command", action=f"Get-Item {name}", cwd=str(tmp_path)
        )
        result = node._exec_command(AgentContext())
        assert result["success"] is expected
        assert (result["returncode"] == 0) is expected
