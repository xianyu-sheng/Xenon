"""Every broad `except` in the core must say why it is broad (#122).

`except Exception` is not a bug by itself — a broken probe, a dead approval UI or
a ledger that cannot be read must not take the run down.  The bug is a broad
catch that nobody can explain six months later: it hides the one failure the
reader needs, and it turns "we handle this" into "we ignore this".

So the rule here is narrow and enforceable:

* **core** (`kernel`, `mcp`, `ledger`, `harness`, `replay`, `external`) — every
  broad handler must be explained.  Accepted forms: the inline
  `# noqa: BLE001 — <reason>` (what most of the tree already uses), or a
  `# broad-ok: <reason>` line directly above the `except`.  Both are checked by
  this script; the second one exists because a comment on an *existing* line
  makes the patch-coverage gate treat that line as new code.
* **everywhere else** — the same rule, via a ratchet on *unjustified* handlers
  only.  Counting raw broad catches measured the wrong thing: 181 of the 361
  were already explained, and an honest `except Exception  # why` was being
  treated exactly like a silent one.  A broad handler that says why is not the
  problem; a silent one is.

Run: `python scripts/check_broad_except.py` (also exercised by
`tests/test_broad_except_guard.py`, so it runs on all three platforms).
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "xenon"

#: Directories/files where a broad handler must be justified.  These are the
#: ones a run depends on for correctness of its *record*.
CORE = (
    "kernel",
    "mcp",
    "ledger",
    "harness",
    # Projections: they decide what a reader is told, so their error handling
    # must be explained like the kernel's.
    "replay.py",
    "external.py",
    "observability.py",
)

#: Unjustified broad handlers outside the core.  Was 361 when the guard counted
#: every handler; after switching to "silent ones only" the measured count is
#: 180.  Lower it whenever you narrow or explain one; never raise it without a
#: reason in the PR.
RATCHET = 155

MARKER = "noqa: BLE001"
ABOVE = "# broad-ok:"


def _iter_files() -> list[Path]:
    return sorted(path for path in ROOT.rglob("*.py") if "__pycache__" not in path.parts)


def _is_core(path: Path) -> bool:
    relative = path.relative_to(ROOT)
    head = relative.parts[0]
    return head in CORE or str(relative) in CORE


def _broad_handlers(path: Path) -> list[tuple[int, str]]:
    """`(lineno, source_line)` for every `except Exception` / `except BaseException`."""

    source = path.read_text(encoding="utf-8", errors="replace")
    lines = source.splitlines()
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:  # a file that cannot parse is a different failure
        raise SystemExit(f"{path}: cannot parse: {exc}") from exc
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ExceptHandler):
            continue
        caught = node.type
        names = []
        if isinstance(caught, ast.Name):
            names = [caught.id]
        elif isinstance(caught, ast.Tuple):
            names = [item.id for item in caught.elts if isinstance(item, ast.Name)]
        if set(names) & {"Exception", "BaseException"}:
            text = lines[node.lineno - 1] if node.lineno <= len(lines) else ""
            above = lines[node.lineno - 2] if node.lineno >= 2 else ""
            found.append(
                (node.lineno, text if MARKER in text else above + chr(10) + text)
            )
    return found


def main() -> int:
    unjustified: list[str] = []
    core_total = 0
    other_total = 0
    other_unjustified = 0
    for path in _iter_files():
        for lineno, text in _broad_handlers(path):
            relative = path.relative_to(ROOT).as_posix()
            if _is_core(path):
                core_total += 1
                explained = MARKER in text or ABOVE in text
                if not explained:
                    unjustified.append(f"{relative}:{lineno}: {text.strip()}")
            else:
                other_total += 1
                if not (MARKER in text or ABOVE in text):
                    other_unjustified += 1

    problems: list[str] = []
    if unjustified:
        problems.append(
            "broad handlers in the core without a reason:\n  "
            + "\n  ".join(unjustified)
            + "\n\n  add `# noqa: BLE001 — <why the breadth is correct>` to the "
            "`except` line, or catch something narrower."
        )
    if other_unjustified > RATCHET:
        problems.append(
            f"unjustified broad handlers outside the core grew: "
            f"{other_unjustified} > {RATCHET}. Narrow one, or say why the "
            "breadth is correct (`# noqa: BLE001 — <why>`)."
        )

    if problems:
        print("\n\n".join(problems))
        return 1
    print(
        f"broad-except guard OK: core {core_total} all justified; "
        f"elsewhere {other_total - other_unjustified} justified, "
        f"{other_unjustified}/{RATCHET} silent (ratchet)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
