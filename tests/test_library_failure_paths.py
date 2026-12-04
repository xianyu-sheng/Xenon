"""The narrowed failure paths in `xenon.repl.library` (#122).

Narrowing `except Exception` to `except OSError` is only safe if something
actually exercises those branches: an unreachable handler is a handler that
breaks on the first real disk error.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from xenon.repl import library as lib


@pytest.fixture
def cache(tmp_path: Path, monkeypatch) -> Path:
    """Point both caches at a temp dir; no test may touch ~/.xenon."""

    mcp = tmp_path / "mcp.cache.json"
    skill = tmp_path / "skill.cache.yaml"
    monkeypatch.setattr(lib, "_USER_DATA", tmp_path)
    monkeypatch.setattr(lib, "_CACHE_MCP", mcp)
    monkeypatch.setattr(lib, "_CACHE_SKILL", skill)
    return tmp_path


def test_cache_valid_answers_false_when_stat_fails(cache: Path, monkeypatch) -> None:
    monkeypatch.setattr(Path, "stat", lambda self, *a, **k: (_ for _ in ()).throw(OSError("gone")))

    assert lib._cache_valid(cache / "whatever") is False


def test_a_github_yaml_that_does_not_parse_falls_back(cache: Path, monkeypatch) -> None:
    monkeypatch.setattr(lib, "_http_fetch_json", lambda *a, **k: (False, "offline"))
    monkeypatch.setattr(lib, "_http_fetch", lambda *a, **k: (True, "not: [valid"))

    mcp = lib.MCPLibrary()
    mcp.load(force_refresh=True)

    # The fallback list still loads; the bad YAML only costs the cloud entries.
    assert mcp._entries


def test_a_cache_that_cannot_be_written_is_not_a_load_failure(
    cache: Path, monkeypatch
) -> None:
    monkeypatch.setattr(lib, "_http_fetch_json", lambda *a, **k: (False, "offline"))
    monkeypatch.setattr(
        lib,
        "_http_fetch",
        lambda *a, **k: (True, "servers:\n  - name: one\n    command: npx\n"),
    )
    blocker = cache / "blocker"
    blocker.write_text("x", encoding="utf-8")
    # mkdir(parents=True) on a path whose parent is a file raises OSError.
    monkeypatch.setattr(lib, "_USER_DATA", blocker / "nested")
    monkeypatch.setattr(lib, "_CACHE_MCP", blocker / "nested" / "mcp.json")

    mcp = lib.MCPLibrary()
    mcp.load(force_refresh=True)

    assert mcp._entries


def test_a_corrupt_cache_is_a_miss(cache: Path, monkeypatch) -> None:
    (cache / "mcp.cache.json").write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(lib, "_http_fetch_json", lambda *a, **k: (False, "offline"))
    monkeypatch.setattr(lib, "_http_fetch", lambda *a, **k: (False, "offline"))

    mcp = lib.MCPLibrary()
    mcp.load(force_refresh=False)

    assert mcp._entries  # fallback, not an exception


def test_a_skill_cache_that_cannot_be_written_is_not_a_load_failure(
    cache: Path, monkeypatch
) -> None:
    blocker = cache / "blocker2"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setattr(lib, "_USER_DATA", blocker / "nested")
    monkeypatch.setattr(lib, "_CACHE_SKILL", blocker / "nested" / "skill.yaml")
    monkeypatch.setattr(
        lib, "_http_fetch", lambda *a, **k: (True, "skills:\n  - name: one\n    steps: [a]\n")
    )

    skills = lib.SkillLibrary()
    skills.load(force_refresh=True)

    assert skills._entries


def test_a_corrupt_skill_cache_is_a_miss(cache: Path, monkeypatch) -> None:
    (cache / "skill.cache.yaml").write_text("skills: [", encoding="utf-8")
    monkeypatch.setattr(lib, "_http_fetch", lambda *a, **k: (False, "offline"))

    skills = lib.SkillLibrary()
    skills.load(force_refresh=False)

    assert skills._entries  # built-in fallback


def test_the_age_label_survives_a_stat_failure(cache: Path, monkeypatch) -> None:
    skills = lib.SkillLibrary()
    skills._source = "cache"
    monkeypatch.setattr(Path, "stat", lambda self, *a, **k: (_ for _ in ()).throw(OSError("gone")))

    assert "0 分钟前" in skills.source_label


def test_the_mcp_age_label_survives_a_stat_failure(cache: Path, monkeypatch) -> None:
    mcp = lib.MCPLibrary()
    mcp._source = "cache"
    monkeypatch.setattr(Path, "stat", lambda self, *a, **k: (_ for _ in ()).throw(OSError("gone")))

    assert "0 分钟前" in mcp.source_label
