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


# ── the narrowed handlers keep their error contract (#122 round two) ────────


def test_ast_analyzer_reports_a_file_it_cannot_read(tmp_path: Path) -> None:
    from xenon.utils.ast_analyzer import ASTAnalyzer

    # A directory is caught earlier as a permission error on this platform; the
    # contract worth locking is the same either way: no exception, an error result.
    result = ASTAnalyzer().analyze_file(tmp_path)

    assert result.syntax_errors
    assert result.syntax_valid is False


def test_ast_analyzer_reports_when_the_fallback_read_also_fails(tmp_path: Path) -> None:
    """UTF-8 fails → latin-1 fallback → that read fails too."""

    from xenon.utils.ast_analyzer import ASTAnalyzer

    target = tmp_path / "x.py"
    target.write_bytes(b"\xff\xfe\x00bad")
    real_read = Path.read_text
    calls = {"n": 0}

    def _read(self, *args, **kwargs):
        calls["n"] += 1
        if self == target and calls["n"] > 1:
            raise OSError("gone")
        return real_read(self, *args, **kwargs)

    monkeypatched = __import__("pytest").MonkeyPatch()
    try:
        monkeypatched.setattr(Path, "read_text", _read)
        result = ASTAnalyzer().analyze_file(target)
    finally:
        monkeypatched.undo()

    assert result.syntax_errors
    assert "文件读取失败" in result.syntax_errors[0]


def test_code_index_skips_a_file_it_cannot_read(tmp_path: Path) -> None:
    from xenon.utils.code_index import CodeIndex

    index = CodeIndex(tmp_path)

    assert index.index_file(tmp_path) == []


def test_find_references_skips_files_that_disappear(tmp_path: Path) -> None:
    from xenon.utils.code_index import CodeIndex

    index = CodeIndex(tmp_path)
    target = tmp_path / "a.py"
    target.write_text("value = 1\n", encoding="utf-8")
    index.index_file(target)
    target.unlink()  # indexed, then gone

    assert index.find_references("value") == []


def test_rename_reports_a_definition_file_it_cannot_read(tmp_path: Path) -> None:
    from xenon.utils.refactor import RefactorEngine

    result = RefactorEngine(tmp_path).rename_symbol(
        "old", "new", definition_file=str(tmp_path)
    )

    assert result["success"] is False
    assert result["errors"]


def test_pricing_load_ignores_a_broken_file(tmp_path: Path) -> None:
    from xenon.utils.deepseek_cache import CacheTracker

    path = tmp_path / "pricing.yaml"
    path.write_text("model: [unclosed\n", encoding="utf-8")

    tracker = CacheTracker.__new__(CacheTracker)
    tracker._custom_pricing = {}
    tracker._load_pricing(path)  # must not raise

    assert tracker._custom_pricing == {}


def test_ast_analyzer_reports_a_generic_oserror(tmp_path: Path) -> None:
    """The final `except OSError` is not the PermissionError branch above it."""

    from xenon.utils.ast_analyzer import ASTAnalyzer

    target = tmp_path / "x.py"
    target.write_text("x = 1\n", encoding="utf-8")
    real_read = Path.read_text

    def _read(self, *args, **kwargs):
        if self == target:
            raise OSError("device not ready")
        return real_read(self, *args, **kwargs)

    monkeypatch = __import__("pytest").MonkeyPatch()
    try:
        monkeypatch.setattr(Path, "read_text", _read)
        result = ASTAnalyzer().analyze_file(target)
    finally:
        monkeypatch.undo()

    assert result.syntax_errors
    assert "device not ready" in result.syntax_errors[0]


def test_index_file_returns_empty_when_the_read_fails(tmp_path: Path) -> None:
    from xenon.utils.code_index import CodeIndex

    target = tmp_path / "a.py"
    target.write_text("x = 1\n", encoding="utf-8")
    real_read = Path.read_text

    def _read(self, *args, **kwargs):
        if self == target.resolve():
            raise OSError("gone")
        return real_read(self, *args, **kwargs)

    monkeypatch = __import__("pytest").MonkeyPatch()
    try:
        monkeypatch.setattr(Path, "read_text", _read)
        indexed = CodeIndex(tmp_path).index_file(target)
    finally:
        monkeypatch.undo()

    assert indexed == []


def test_marking_a_truncated_plain_text_reply_appends_the_marker() -> None:
    from xenon.utils.llm_client import _mark_truncated

    out = _mark_truncated("just a sentence, not json")

    assert out.startswith("just a sentence")
    assert "被截断" in out


def test_marking_a_truncated_json_reply_marks_the_field() -> None:
    from xenon.utils.llm_client import _mark_truncated

    out = _mark_truncated('{"final_answer": "partial"}')

    assert "partial" in out
    assert "被截断" in out


def test_explained_handlers_outside_the_core_do_not_count_against_the_ratchet(
    tmp_path: Path, capsys
) -> None:
    """Counting raw broad catches punished disclosure: an honest `# why` looked
    exactly like a silent `except`.  The ratchet must measure silence."""

    module = _load_guard()
    _tree(
        tmp_path,
        {
            "repl/justified.py": (
                "try:\n    pass\n"
                "except Exception:  # noqa: BLE001 — a panel must not kill the session\n"
                "    pass\n"
            ),
            "repl/above.py": (
                "try:\n    pass\n"
                "# broad-ok: best effort\n"
                "except Exception:\n    pass\n"
            ),
        },
    )
    module.ROOT = tmp_path
    module.RATCHET = 0

    assert module.main() == 0
    assert "2 justified" in capsys.readouterr().out


def test_a_silent_handler_outside_the_core_still_counts(tmp_path: Path, capsys) -> None:
    module = _load_guard()
    _tree(
        tmp_path,
        {"repl/silent.py": "try:\n    pass\nexcept Exception:\n    pass\n"},
    )
    module.ROOT = tmp_path
    module.RATCHET = 0

    assert module.main() == 1
    assert "unjustified" in capsys.readouterr().out.lower()
