"""The DeepSeek Harness market index must satisfy their validator's rules.

The index is generated (`integrations/dsh-market/make_index.py`) and pinned to a
commit, so it goes stale on its own.  These tests mirror the rules enforced by
`@deepseek-ai/dsh-plugin-market-index` 0.2.1-rc.5 — read out of DeepSeek
Harness's own package and verified against it with node — so CI catches a
broken index without needing node.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "integrations" / "dsh-market" / "index.json"
PLUGIN = ROOT / "integrations" / "dsh-plugin-xenon"

SEMVER = re.compile(
    r"^(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)"
    r"(?:-(?:\d*[a-zA-Z-][0-9a-zA-Z-]*|\d+)(?:\.(?:\d*[a-zA-Z-][0-9a-zA-Z-]*|\d+))*)?"
    r"(?:\+[0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*)?$"
)
COMMIT = re.compile(r"^[0-9a-f]{40}$")
PACKAGE_NAME = re.compile(r"^(?:@[a-z0-9][a-z0-9._~-]*/)?[a-z0-9][a-z0-9._~-]*$")
PATH_SEGMENT = re.compile(r"^[A-Za-z0-9._@+-]+$")


def _index() -> dict:
    return json.loads(INDEX.read_text(encoding="utf-8"))


def _localized(value: object, where: str) -> None:
    if isinstance(value, str):
        assert value.strip(), where
        return
    assert isinstance(value, dict), f"{where} must be a string or a language table"
    assert "en" in value, f"{where} must contain en"
    for language, text in value.items():
        assert re.fullmatch(r"[a-z]{2,8}(?:-[a-z0-9]{1,8})*", language), language
        assert isinstance(text, str) and text.strip(), f"{where}.{language}"


def test_the_index_has_the_format_their_reader_requires() -> None:
    index = _index()

    assert index["format"] == 1
    _localized(index["title"], "$.title")
    if "description" in index:
        _localized(index["description"], "$.description")
    assert isinstance(index["plugins"], list) and index["plugins"]


def test_every_plugin_entry_is_installable() -> None:
    index = _index()
    declared_categories = set((index.get("metadata") or {}).get("categories") or {})
    declared_labels = set((index.get("metadata") or {}).get("labels") or {})
    names: set[str] = set()

    for position, plugin in enumerate(index["plugins"]):
        where = f"$.plugins[{position}]"
        name = plugin["name"]
        assert PACKAGE_NAME.fullmatch(name) and len(name) <= 214, f"{where}.name"
        assert name not in names, f"{where}.name duplicates {name}"
        names.add(name)
        for key in ("title", "description"):
            if key in plugin:
                _localized(plugin[key], f"{where}.{key}")
        metadata = plugin.get("metadata") or {}
        if "category" in metadata:
            assert metadata["category"] in declared_categories, f"{where}.metadata.category"
        for label in metadata.get("labels") or ():
            assert label in declared_labels, f"{where}.metadata.labels"
        assert plugin["versions"], f"{where}.versions must not be empty"


def test_every_version_is_pinned_and_precise() -> None:
    for plugin in _index()["plugins"]:
        seen: set[str] = set()
        for position, version in enumerate(plugin["versions"]):
            where = f"{plugin['name']}.versions[{position}]"
            assert SEMVER.fullmatch(version["version"]), f"{where}.version"
            assert version["version"] not in seen, f"{where}.version duplicated"
            seen.add(version["version"])
            # Unix seconds: a string or a millisecond value fails their validator.
            stamp = version["publishTimestamp"]
            assert isinstance(stamp, int) and 0 <= stamp < 10**11, f"{where}.publishTimestamp"
            source = version["source"]
            if source["type"] == "git":
                assert source["url"].startswith("https://"), f"{where}.source.url"
                assert not source["url"].endswith((".tgz", ".tar.gz")), f"{where}.source.url"
                assert COMMIT.fullmatch(source["commit"]), f"{where}.source.commit"
                assert len([s for s in source["url"].split("/")[3:] if s]) >= 2
                for segment in source.get("path", "").split("/"):
                    assert segment not in {"", ".", ".."}, f"{where}.source.path"
                    assert PATH_SEGMENT.fullmatch(segment), f"{where}.source.path"
            else:
                assert source["type"] == "npm", f"{where}.source.type"


def test_the_index_points_at_this_plugin_and_its_own_version() -> None:
    """A stale pin is the failure mode: the entry must describe *this* package."""

    manifest = json.loads((PLUGIN / "package.json").read_text(encoding="utf-8"))
    entry = _index()["plugins"][0]

    assert entry["name"] == manifest["name"]
    assert entry["versions"][0]["version"] == manifest["version"]
    assert entry["versions"][0]["source"]["path"] == "integrations/dsh-plugin-xenon"
    assert entry["repository"]["directory"] == "integrations/dsh-plugin-xenon"


def test_the_bundle_is_configuration_only() -> None:
    """If this package ever grows runtime code, the claim above stops being true."""

    manifest = json.loads((PLUGIN / "package.json").read_text(encoding="utf-8"))
    assert manifest["dsh"]["bundle"]["patch"] == "./cordis.patch.yml"
    patch = (PLUGIN / "cordis.patch.yml").read_text(encoding="utf-8")
    assert "@deepseek-ai/dsh-mcp-client" in patch
    assert "mcp-serve" in patch
    # Read-only is the whole point: these tools answer questions, they do not act.
    assert "--permission', 'read-only'" in patch
    code = (PLUGIN / "lib" / "index.js").read_text(encoding="utf-8")
    body = "\n".join(
        line for line in code.splitlines() if not line.strip().startswith("//")
    )
    assert body.strip() == "export {};"
