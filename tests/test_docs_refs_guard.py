"""The docs-reference guard must actually fail on a stale path."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_docs_refs.py"


def _run() -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT)],
        capture_output=True,
        encoding="utf-8",
        env=dict(os.environ, PYTHONIOENCODING="utf-8"),
        cwd=ROOT,
    )


def test_the_repository_docs_are_consistent():
    result = _run()

    assert result.returncode == 0, result.stdout + result.stderr
    assert "guard OK" in result.stdout


def _an_archival_document() -> Path:
    """Find one by its marker, not by path: docs get regrouped, markers do not."""

    for doc in sorted((ROOT / "docs").rglob("*.md")):
        if "历史文档（归档）" in doc.read_text(encoding="utf-8", errors="replace"):
            return doc
    raise AssertionError("no archival document left to test the escape hatch with")


def test_the_guard_fails_on_a_missing_module():
    doc = ROOT / "docs" / "README.md"
    original = doc.read_bytes()
    try:
        doc.write_bytes(original + b"\n`xenon/engine/react_engine.py`\n")
        result = _run()
        assert result.returncode == 1
        assert "react_engine.py" in result.stdout
        assert "历史文档（归档）" in result.stdout
    finally:
        doc.write_bytes(original)


def test_an_archival_document_may_describe_the_past():
    """The marker is the only escape hatch, and it must work."""

    doc = _an_archival_document()
    text = doc.read_text(encoding="utf-8")

    assert "历史文档（归档）" in text
    assert _run().returncode == 0
