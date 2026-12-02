"""`except Exception` in the core must say why (#122), and the rest may not grow.

The guard is a script so CI and a developer see the same verdict; this test
exists so the guard actually runs on every platform (the CI job is Linux-only,
and a Windows developer should not discover a violation at push time).
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_every_core_broad_handler_carries_a_reason() -> None:
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "check_broad_except.py")],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(ROOT),
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "broad-except guard OK" in result.stdout


def test_the_guard_catches_an_unjustified_handler(tmp_path: Path) -> None:
    """A guard nobody has seen fail is a guard nobody can trust."""

    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "check_broad_except", ROOT / "scripts" / "check_broad_except.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    sample = tmp_path / "sample.py"
    sample.write_text(
        "try:\n    pass\nexcept Exception:\n    pass\n",
        encoding="utf-8",
    )

    handlers = module._broad_handlers(sample)

    assert [line for line, _text in handlers] == [3]
    assert module.MARKER not in handlers[0][1]

    annotated = tmp_path / "annotated.py"
    annotated.write_text(
        "try:\n    pass\nexcept Exception:  # noqa: BLE001 — the reason\n    pass\n",
        encoding="utf-8",
    )
    assert module.MARKER in module._broad_handlers(annotated)[0][1]
