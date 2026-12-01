"""The direction guard has to actually fail, or it is decoration.

`scripts/check_direction.py` is the mechanical half of `docs/DIRECTION.md`:
surface counts are a ratchet, MCP tools must be readable in one glance, and the
things that need one implementation must keep exactly one.  These tests prove
each rule fires — a guard that cannot fail is worse than no guard, because it
looks like coverage.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_direction.py"


def _run() -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT)], capture_output=True, text=True, cwd=ROOT
    )


def _guard():
    sys.path.insert(0, str(SCRIPT.parent))
    try:
        import check_direction  # noqa: PLC0415 — one-off import of a script
    finally:
        sys.path.pop(0)
    return check_direction


def test_the_repository_is_within_its_budget() -> None:
    result = _run()

    assert result.returncode == 0, result.stdout + result.stderr
    assert "direction guard OK" in result.stdout


def test_the_budget_table_covers_every_counted_surface() -> None:
    guard = _guard()

    assert set(guard.BUDGET) == set(guard._counts())


def test_a_surface_above_budget_is_reported(monkeypatch, capsys) -> None:
    """The ratchet: one more tool than the budget says fails the check."""

    guard = _guard()
    monkeypatch.setattr(
        guard,
        "_counts",
        lambda: {**guard.BUDGET, "mcp_tools": guard.BUDGET["mcp_tools"] + 1},
    )
    monkeypatch.setattr(guard, "_mcp_tool_problems", lambda: [])
    monkeypatch.setattr(guard, "_duplicate_sources", lambda: [])

    assert guard.main() == 1
    assert "mcp_tools" in capsys.readouterr().out


def test_an_mcp_tool_without_a_closed_schema_is_reported(monkeypatch) -> None:
    """A tool whose input is open-ended cannot be called safely by a harness."""

    guard = _guard()
    from xenon.mcp import server

    fake = [
        {
            "name": "xenon_open",
            "description": "Does something with an open input.",
            "inputSchema": {"type": "object"},  # no additionalProperties: false
        }
    ]
    monkeypatch.setattr(server, "TOOLS", tuple(fake), raising=True)

    problems = guard._mcp_tool_problems()

    assert any("additionalProperties" in problem for problem in problems), problems


def test_every_mcp_description_is_one_glance(monkeypatch) -> None:
    """The rule that matters: a harness must be able to choose a tool by reading
    one sentence, so a runaway description is a defect."""

    guard = _guard()
    from xenon.mcp import server

    long_description = "x" * (guard.MAX_TOOL_DESCRIPTION + 1)
    fake = [{"name": "xenon_too_long", "description": long_description, "inputSchema": {"additionalProperties": False}}]
    monkeypatch.setattr(server, "TOOLS", tuple(fake), raising=True)

    problems = guard._mcp_tool_problems()

    assert any("one glance" in problem for problem in problems), problems


def test_a_second_implementation_of_a_sensitive_list_is_reported(
    tmp_path: Path, monkeypatch
) -> None:
    """The check that would have caught the pre-#453 duplication."""

    guard = _guard()
    fake_package = tmp_path / "xenon"
    fake_package.mkdir()
    (fake_package / "copy.py").write_text(
        "SYSTEM_WRITE_BLACKLIST = ['C:/Windows']\n", encoding="utf-8"
    )
    monkeypatch.setattr(guard, "ROOT", tmp_path)

    problems = guard._duplicate_sources()

    assert any("SYSTEM_WRITE_BLACKLIST" in problem for problem in problems), problems


def test_a_stray_top_level_document_is_reported(tmp_path: Path, monkeypatch) -> None:
    guard = _guard()
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "README.md").write_text("# index\n", encoding="utf-8")
    (docs / "SOMETHING_NEW.md").write_text("# new surface\n", encoding="utf-8")
    monkeypatch.setattr(guard, "ROOT", tmp_path)
    monkeypatch.setattr(
        guard,
        "_counts",
        lambda: {
            "mcp_tools": 0,
            "core_specs": 0,
            "repl_command_groups": 0,
            "docs_entry": 2,
        },
    )
    monkeypatch.setattr(guard, "_mcp_tool_problems", lambda: [])
    monkeypatch.setattr(guard, "_duplicate_sources", lambda: [])

    exit_code = guard.main()

    assert exit_code == 1


def test_the_budget_is_a_number_not_a_guess() -> None:
    guard = _guard()

    assert all(isinstance(value, int) and value > 0 for value in guard.BUDGET.values())
    # JSON-serialisable so a future dashboard can read it without importing.
    assert json.loads(json.dumps(guard.BUDGET)) == guard.BUDGET
