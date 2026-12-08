"""The single loop declares its phases; the mode catalog is gone.

The seven engines became one kernel loop (#202/#310), and the retired "thinking
mode" names were only ``LoopProfile`` presets of that loop.  That surface has
now been removed entirely: there is exactly one loop, so there is nothing to
list or select.  These tests pin what survived — the loop's own profile and the
one formatter that describes it — and that the catalog names stay gone.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from xenon.kernel.strategies import DEFAULT_PROFILE, LoopProfile
from xenon.modes import describe_loop, loop_phases


def test_the_single_loop_profile_declares_plan_then_stepwise_react():
    profile = DEFAULT_PROFILE
    assert isinstance(profile, LoopProfile)
    assert profile.plan is True
    assert profile.step_scope is True
    assert profile.step_calls == 8
    assert profile.step_reflect is True
    # No finish-reflection round and no separate plan review: the default is
    # one loop that plans, acts stepwise and verifies each step.
    assert profile.reflect_rounds == 0
    assert profile.plan_review is False


def test_the_mode_catalog_names_are_gone():
    """The retired selectable-mode surface must not come back."""
    import xenon.modes as modes

    for name in (
        "MODE_CATALOG",
        "ModeSpec",
        "get_mode",
        "loop_profile_for",
        "distinct_modes",
        "aliases_of",
        "DEFAULT_MODE",
    ):
        assert not hasattr(modes, name), name


def test_the_formatter_describes_the_one_loop():
    assert loop_phases() == "Plan → React（逐步） → Reflect（每步校验）"
    assert describe_loop() == "单循环 · Plan → React（逐步） → Reflect（每步校验）"


def test_model_registry_import_does_not_load_legacy_engine():
    """Reading loop metadata must not import the retired engine skeleton."""

    code = """
import sys
import xenon.repl.model_registry

assert "xenon.engine.registry" not in sys.modules, sorted(sys.modules)
assert "xenon.engine.builtin_engines" not in sys.modules, sorted(sys.modules)
print("ok")
"""
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert result.returncode == 0, result.stderr
    assert "ok" in result.stdout
