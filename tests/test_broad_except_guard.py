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


def _load_guard():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "check_broad_except", ROOT / "scripts" / "check_broad_except.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _tree(root: Path, files: dict[str, str]) -> None:
    for name, body in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")


def test_the_guard_fails_the_build_on_an_unjustified_core_handler(
    tmp_path: Path, capsys
) -> None:
    module = _load_guard()
    _tree(tmp_path, {"kernel/thing.py": "try:\n    pass\nexcept Exception:\n    pass\n"})
    module.ROOT = tmp_path

    assert module.main() == 1
    assert "broad handlers in the core without a reason" in capsys.readouterr().out


def test_the_guard_passes_when_the_core_handler_carries_a_reason(
    tmp_path: Path, capsys
) -> None:
    module = _load_guard()
    _tree(
        tmp_path,
        {
            "kernel/thing.py": (
                "try:\n    pass\nexcept Exception:  # noqa: BLE001 — a probe must not stop the run\n    pass\n"
            )
        },
    )
    module.ROOT = tmp_path

    assert module.main() == 0
    assert "broad-except guard OK" in capsys.readouterr().out


def test_the_ratchet_stops_the_rest_of_the_tree_from_growing(
    tmp_path: Path, capsys
) -> None:
    module = _load_guard()
    _tree(
        tmp_path,
        {
            "repl/one.py": "try:\n    pass\nexcept Exception:\n    pass\n",
            "repl/two.py": "try:\n    pass\nexcept BaseException:\n    pass\n",
        },
    )
    module.ROOT = tmp_path
    module.RATCHET = 1

    assert module.main() == 1
    assert "grew" in capsys.readouterr().out.lower()


def test_a_tuple_of_exceptions_counts_as_broad_too(tmp_path: Path) -> None:
    module = _load_guard()
    _tree(
        tmp_path,
        {"kernel/t.py": "try:\n    pass\nexcept (ValueError, Exception) as exc:\n    raise\n"},
    )
    module.ROOT = tmp_path

    assert [line for line, _ in module._broad_handlers(tmp_path / "kernel" / "t.py")] == [3]


def test_a_file_that_cannot_parse_is_reported_not_ignored(tmp_path: Path) -> None:
    module = _load_guard()
    broken = tmp_path / "broken.py"
    broken.write_text("def f(:\n", encoding="utf-8")

    try:
        module._broad_handlers(broken)
    except SystemExit as exc:
        assert "cannot parse" in str(exc)
    else:  # pragma: no cover - the guard must never silently skip a broken file
        raise AssertionError("a syntax error must not be silently skipped")
