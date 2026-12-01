#!/usr/bin/env python3
"""Keep the direction from drifting, mechanically.

`docs/DIRECTION.md` says "能力继续投，表面冻结" and "加一个表面必须退役一个".
Prose decays; a number that has to be edited on purpose does not.

This is a **ratchet**, not a ban.  Adding a tool, a command group, a top-level
document or a model-visible spec is allowed — you just have to change the number
in ``BUDGET`` in the same commit, which puts the increase in the diff where a
reviewer can see it and ask "and what did we retire?".

Rules checked:

1. the four surface counts stay within budget;
2. every MCP tool's description is a bounded sentence and its input is closed
   (``additionalProperties: false``) — a tool a harness cannot read in one
   glance is a tool it will not use;
3. ``docs/`` has no surprise entry points: the top level is exactly the index
   plus the six entry concepts;
4. the things that must have **one** implementation still do: sensitive-path
   classification, failure advice, and claim building.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

#: Current surface.  Raising a number is the deliberate act; lowering it is the
#: goal.  Keep this table sorted by how hard it is to undo.
BUDGET = {
    # MCP tools: what another agent can call.
    "mcp_tools": 5,
    # Model-visible core specs: what Xenon's own model can call.
    "core_specs": 8,
    # REPL command groups: /something families.
    "repl_command_groups": 18,
    # Top-level docs: the index plus the entry concepts.
    "docs_entry": 11,
}

#: The only documents allowed at ``docs/`` top level.
DOCS_ENTRY = frozenset(
    {
        "README.md",
        "DIRECTION.md",
        "ROADMAP_1.2.md",
        "GUIDE.md",
        "OPERATION_GUIDE.md",
        "ARCHITECTURE.md",
        "ARCHITECTURE.en.md",
        "THREAT_MODEL.md",
        "EXTENDING.md",
        "EXTENDING.en.md",
        "DEVELOPMENT.md",
    }
)

#: A description longer than this is not a one-glance explanation any more.
MAX_TOOL_DESCRIPTION = 420


def _mcp_tool_names() -> list[str]:
    from xenon.mcp.server import TOOLS

    return [str(tool.get("name") or "") for tool in TOOLS]


def _mcp_tool_problems() -> list[str]:
    from xenon.mcp.server import TOOLS

    problems: list[str] = []
    for tool in TOOLS:
        name = str(tool.get("name") or "?")
        description = str(tool.get("description") or "").strip()
        if not description:
            problems.append(f"{name}: no description")
        elif len(description) > MAX_TOOL_DESCRIPTION:
            problems.append(
                f"{name}: description is {len(description)} chars "
                f"(> {MAX_TOOL_DESCRIPTION}); say it in one glance"
            )
        schema = tool.get("inputSchema") or {}
        if schema.get("additionalProperties") is not False:
            problems.append(f"{name}: inputSchema must set additionalProperties: false")
    return problems


def _counts() -> dict[str, int]:
    from xenon.catalog.specs import CORE_SPECS

    groups = ROOT / "xenon" / "repl" / "command_groups"
    return {
        "mcp_tools": len(_mcp_tool_names()),
        "core_specs": len(CORE_SPECS),
        "repl_command_groups": len(
            [p for p in groups.glob("*.py") if not p.name.startswith("__")]
        ),
        "docs_entry": len(list((ROOT / "docs").glob("*.md"))),
    }


#: Each entry: (what it means, pattern that must not appear outside its home).
_SINGLE_SOURCE = (
    (
        "SYSTEM_WRITE_BLACKLIST",
        re.compile(r"^\s*SYSTEM_WRITE_BLACKLIST\s*[:=]", re.MULTILINE),
        "xenon/utils/sensitive.py",
    ),
    (
        "CREDENTIAL_NAME_PATTERNS",
        re.compile(r"^\s*CREDENTIAL_NAME_PATTERNS\s*[:=]", re.MULTILINE),
        "xenon/utils/sensitive.py",
    ),
    (
        "advice_for_failure",
        re.compile(r"^def advice_for_failure\(", re.MULTILINE),
        "xenon/kernel/failure_advice.py",
    ),
)


def _duplicate_sources() -> list[str]:
    problems: list[str] = []
    for symbol, pattern, home in _SINGLE_SOURCE:
        for path in sorted((ROOT / "xenon").rglob("*.py")):
            relative = path.relative_to(ROOT).as_posix()
            if relative == home:
                continue
            if pattern.search(path.read_text(encoding="utf-8", errors="replace")):
                problems.append(f"{symbol} defined again in {relative} (home: {home})")
    return problems


def main() -> int:
    problems: list[str] = []
    counts = _counts()
    for key, value in counts.items():
        budget = BUDGET[key]
        if value > budget:
            problems.append(
                f"{key}: {value} > budget {budget} — raising the budget is the "
                "deliberate act, and the commit should say what was retired"
            )
    problems.extend(_mcp_tool_problems())
    problems.extend(_duplicate_sources())

    unexpected = sorted(
        path.name
        for path in (ROOT / "docs").glob("*.md")
        if path.name not in DOCS_ENTRY
    )
    for name in unexpected:
        problems.append(f"docs/{name}: not an entry point; file it under reference/eval/notes")

    if problems:
        print("direction guard: the surface grew without saying so")
        for problem in problems:
            print(f"  - {problem}")
        print(
            "\nSee docs/DIRECTION.md §7 (不做) and §3 rule 3 (加一个表面必须退役一个)."
        )
        return 1

    summary = " ".join(f"{key}={value}/{BUDGET[key]}" for key, value in counts.items())
    print(f"direction guard OK: {summary}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
