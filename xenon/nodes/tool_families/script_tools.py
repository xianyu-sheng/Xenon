"""Safe-ish inline script execution without shell quoting (C4).

``python -c`` and PowerShell ``$()`` are blocked at the shell boundary because
they hide a payload from the visible-command scanner.  The same code can be
written to a workspace script and executed directly, so this tool provides that
path explicitly instead of making the model fight shell quoting.

This is execution convenience, not a sandbox: the command tool already runs
arbitrary commands under the permission gate, and this tool is registered as
SENSITIVE for the same approval semantics.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from xenon.engine.tool_runtime import backend_argv
from xenon.nodes.network_security import SecurityError

_VALID_LANGUAGES = {"python", "powershell", "pwsh"}


def _looks_like_powershell(code: str) -> bool:
    """Best-effort detection for PowerShell snippets passed without language.

    A ``$`` variable or a common cmdlet at line start is not valid Python, so
    switching is safe. This matters because the model often sends
    ``run_script(code=...)`` without the optional language field.
    """
    stripped = code.lstrip()
    if stripped.startswith("$") or "$env:" in code:
        return True
    markers = (
        "Write-Output",
        "Write-Host",
        "Join-Path",
        "Set-Location",
        "Get-ChildItem",
        "New-Item",
        "Remove-Item",
        "Select-Object",
        "Out-Null",
        "ErrorActionPreference",
    )
    return any(marker in code for marker in markers)


class ScriptToolsMixin:
    """Mixin providing the built-in ``run_script`` action."""

    def _run_script(self, context: Any) -> dict[str, Any]:
        language = str(getattr(self, "language", "python") or "python").strip().lower()
        # Direct ToolNode construction may use the weather-style ``lang`` alias.
        raw_lang = str(getattr(self, "lang", "") or "").strip().lower()
        if language == "python" and raw_lang in _VALID_LANGUAGES:
            language = raw_lang
        code = str(getattr(self, "code", "") or "")
        if language == "python" and _looks_like_powershell(code):
            language = "powershell"
        if language not in _VALID_LANGUAGES:
            return {
                "action_type": "run_script",
                "success": False,
                "content": "",
                "error": f"不支持的 language: {language}（可选: python, powershell）",
            }
        if not code.strip():
            return {
                "action_type": "run_script",
                "success": False,
                "content": "",
                "error": "run_script 需要非空 code",
            }

        workdir = Path(getattr(self, "cwd", None) or Path.cwd()).resolve()
        temp_dir = workdir / ".xenon_tmp"
        suffix = ".py" if language == "python" else ".ps1"
        script = None
        try:
            prefix = self.command_prefix
            if prefix:
                # The guest may not be able to read private host files. Send
                # code as data without inheriting the operator's terminal.
                target = "-"
            else:
                temp_dir.mkdir(exist_ok=True)
                if temp_dir.is_symlink() or temp_dir.resolve() != temp_dir:
                    raise SecurityError("脚本临时目录不能为链接")
                self._validate_path(str(temp_dir), for_write=True)
                with tempfile.NamedTemporaryFile(
                    mode="w", encoding="utf-8", dir=temp_dir, prefix="run_", suffix=suffix,
                    delete=False,
                ) as handle:
                    script = Path(handle.name)
                    handle.write(code)
                target = str(script)
            if language == "python":
                argv = ["python" if prefix else sys.executable, target]
            else:
                argv = [
                    "pwsh" if prefix else "powershell", "-NoProfile",
                    "-ExecutionPolicy", "Bypass", "-File", target,
                ]
            argv = backend_argv(prefix, self.command_prelude, argv)
            proc = subprocess.run(
                argv,
                cwd=str(workdir),
                capture_output=True,
                input=code + "\n" if prefix else None,
                stdin=None if prefix else subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=getattr(self, "timeout", 60),
            )
        except (OSError, SecurityError) as exc:
            return {
                "action_type": "run_script",
                "success": False,
                "content": "",
                "language": language,
                "script": str(script) if script else "",
                "error": f"{language} 不可用: {exc}",
            }
        except subprocess.TimeoutExpired:
            return {
                "action_type": "run_script",
                "success": False,
                "content": "",
                "language": language,
                "script": str(script) if script else "",
                "error": f"run_script 超时 ({getattr(self, 'timeout', 60)}s)",
            }
        finally:
            # The generated helper is not a deliverable.  Leaving it under
            # .xenon_tmp was a recurring source of dirty worktrees.
            try:
                if script is not None:
                    script.unlink(missing_ok=True)
            except OSError:
                pass

        output = (proc.stdout or "") + (proc.stderr or "")
        return {
            "action_type": "run_script",
            "language": language,
            "script": str(script) if script else "",
            "returncode": proc.returncode,
            "stdout": proc.stdout,
            "stderr": proc.stderr,
            "content": output.strip(),
            "success": proc.returncode == 0,
            "error": None if proc.returncode == 0 else output.strip()[:500],
        }
