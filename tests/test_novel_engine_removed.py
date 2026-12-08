from __future__ import annotations

import importlib.util

from xenon.repl.commands import COMMANDS
from xenon.repl import model_registry


def test_novel_is_not_a_mode_command_or_importable_engine():
    assert "/novel" not in COMMANDS
    assert importlib.util.find_spec("xenon.engine.novel_engine") is None
    assert importlib.util.find_spec("xenon.engine.novel_manager") is None


def test_builtin_modes_are_gone():
    """The registry no longer owns a builtin mode catalog to check against."""
    assert not hasattr(model_registry, "BUILTIN_MODES")
