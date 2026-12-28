"""C4: run_script executes inline Python/PowerShell without shell quoting."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from xenon.engine.context import AgentContext
from xenon.nodes.tool_node import ToolNode


def test_run_python_script(tmp_path) -> None:
    result = ToolNode(
        "t",
        action_type="run_script",
        language="python",
        code="print('run-script-ok')",
        cwd=str(tmp_path),
    ).execute(AgentContext({}))

    assert result["success"] is True
    assert result["returncode"] == 0
    assert "run-script-ok" in result["stdout"]
    assert result["script"].endswith(".py")
    assert not Path(result["script"]).exists()


def test_script_uses_backend_stdin_and_local_private_helpers(tmp_path, monkeypatch):
    import subprocess

    seen = []

    def capture(argv, **kwargs):
        if argv[0] == "backend":
            assert argv == ["backend", "exec", "python", "-"]
            assert kwargs["input"] == "print(1)\n"
        else:
            helper = Path(argv[-1])
            assert kwargs["stdin"] == subprocess.DEVNULL
            assert helper.read_text() == "print(1)"
            seen.append(helper)
        return subprocess.CompletedProcess(argv, 0, "1", "")

    monkeypatch.setattr(subprocess, "run", capture)
    node = ToolNode("t", action_type="run_script", code="print(1)", cwd=str(tmp_path))
    node.bind_command_runtime(("backend", "exec"))
    assert node.execute(AgentContext({}))["success"]
    assert not (tmp_path / ".xenon_tmp").exists()
    node.bind_command_runtime(())
    for _ in range(2):
        assert node.execute(AgentContext({}))["success"]
    assert len(set(seen)) == 2
    assert all(not path.exists() for path in seen)
    (tmp_path / ".xenon_tmp").rmdir()
    try:
        (tmp_path / ".xenon_tmp").symlink_to(tmp_path, target_is_directory=True)
    except OSError:
        return
    assert not node.execute(AgentContext({}))["success"]
    assert len(seen) == 2


def test_run_python_failure_keeps_exit_code_and_stderr(tmp_path) -> None:
    result = ToolNode(
        "t",
        action_type="run_script",
        language="python",
        code="import sys; print('boom', file=sys.stderr); sys.exit(4)",
        cwd=str(tmp_path),
    ).execute(AgentContext({}))

    assert result["success"] is False
    assert result["returncode"] == 4
    assert "boom" in result["stderr"]


def test_run_script_rejects_bad_language_and_empty_code(tmp_path) -> None:
    bad = ToolNode(
        "t", action_type="run_script", language="ruby", code="puts 1", cwd=str(tmp_path)
    ).execute(AgentContext({}))
    assert bad["success"] is False
    assert "不支持的 language" in bad["error"]

    empty = ToolNode(
        "t", action_type="run_script", language="python", code="", cwd=str(tmp_path)
    ).execute(AgentContext({}))
    assert empty["success"] is False
    assert "非空 code" in empty["error"]


@pytest.mark.skipif(
    shutil.which("powershell") is None, reason="PowerShell not available"
)
def test_run_powershell_script(tmp_path) -> None:
    result = ToolNode(
        "t",
        action_type="run_script",
        language="powershell",
        code="Write-Output 'ps-ok'",
        cwd=str(tmp_path),
    ).execute(AgentContext({}))

    assert result["success"] is True
    assert "ps-ok" in result["stdout"]


def test_run_script_is_registered_and_sensitive() -> None:
    from xenon.nodes.tool_registry import BUILTIN_TOOL_METHODS, BUILTIN_TOOL_REGISTRY

    assert "run_script" in BUILTIN_TOOL_METHODS
    assert BUILTIN_TOOL_REGISTRY.get("run_script").risk == "SENSITIVE"


def test_run_script_requires_code_at_the_handler() -> None:
    """The prompt schema lived in the deleted engine; the contract does not.

    A missing/blank ``code`` must still fail closed at the tool itself, which
    is the layer that actually runs something.
    """

    result = ToolNode("t", action_type="run_script", cwd=".").execute(AgentContext({}))

    assert result["success"] is False
    assert "code" in (result.get("error") or result.get("observation") or "")


@pytest.mark.skipif(
    shutil.which("powershell") is None, reason="PowerShell not available"
)
def test_run_script_auto_detects_powershell_without_language(tmp_path) -> None:
    result = ToolNode(
        "t",
        action_type="run_script",
        language="python",  # model default when it omits language
        code="$n = 6 * 7; Write-Output $n",
        cwd=str(tmp_path),
    ).execute(AgentContext({}))

    assert result["success"] is True
    assert result["language"] == "powershell"
    assert "42" in result["stdout"]


def test_run_script_language_alias_survives_normalization() -> None:
    # The model often emits lang=..., and the global weather alias used to
    # steal language from run_script (real #27 replay).
    by_lang = ToolNode.normalize_params(
        {"code": "Write-Output 1", "lang": "powershell"}, action_type="run_script"
    )
    assert by_lang["language"] == "powershell"
    assert "lang" not in by_lang

    by_language = ToolNode.normalize_params(
        {"code": "Write-Output 1", "language": "powershell"}, action_type="run_script"
    )
    assert by_language["language"] == "powershell"

    # Weather still uses lang as its standard field.
    weather = ToolNode.normalize_params({"language": "en"}, action_type="weather")
    assert weather["lang"] == "en"


def test_shell_variable_error_points_to_run_script() -> None:
    from xenon.nodes.tool_node import SecurityError

    node = ToolNode("t", action_type="command", action="if ($LASTEXITCODE -eq 0) { 'ok' }")
    try:
        node.execute(AgentContext({}))
    except SecurityError as exc:
        message = str(exc)
        assert "run_script" in message
        assert "不接受未加引号的 $变量" in message
        assert "赋值并用" not in message
    else:
        raise AssertionError("expected SecurityError")


# The planning prompt that advertised `run_script` as the `python -c`
# alternative lived in the deleted engine.  The tool itself stays covered by
# the execution tests above; the prompt-side hint has no host today.
