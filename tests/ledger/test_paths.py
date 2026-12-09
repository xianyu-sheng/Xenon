"""The ledger directory resolves from one canonical source of truth.

``xenon.ledger.paths`` is the single knob that moves every producer
(headless ``exec``, the REPL, child tasks, trace/replay readers) together.
Priority is env var > ``paths.ledger_dir`` config > ``~/.xenon/ledger``.
"""

from __future__ import annotations

from pathlib import Path

from xenon.ledger import paths


def test_env_override_wins(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XENON_LEDGER_DIR", str(tmp_path))

    assert paths.ledger_root() == tmp_path
    assert paths.repl_ledger_dir() == tmp_path / "repl"


def test_config_value_is_used_when_no_env(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv("XENON_LEDGER_DIR", raising=False)

    import xenon.repl.system_config as system_config

    class _Paths:
        ledger_dir = str(tmp_path / "configured")

    class _Config:
        paths = _Paths()

    monkeypatch.setattr(system_config, "get_config", lambda: _Config())

    assert paths.ledger_root() == tmp_path / "configured"


def test_default_is_home_xenon_ledger(monkeypatch) -> None:
    monkeypatch.delenv("XENON_LEDGER_DIR", raising=False)

    import xenon.repl.system_config as system_config

    class _Paths:
        ledger_dir = ""

    class _Config:
        paths = _Paths()

    monkeypatch.setattr(system_config, "get_config", lambda: _Config())

    assert paths.ledger_root() == Path.home() / ".xenon" / "ledger"


def test_a_broken_config_layer_never_breaks_the_caller(monkeypatch) -> None:
    monkeypatch.delenv("XENON_LEDGER_DIR", raising=False)

    import xenon.repl.system_config as system_config

    def _boom() -> None:
        raise RuntimeError("config unavailable")

    monkeypatch.setattr(system_config, "get_config", _boom)

    assert paths.ledger_root() == Path.home() / ".xenon" / "ledger"
