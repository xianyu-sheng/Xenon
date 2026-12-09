"""The ``xenon ledger-dir`` command reads and sets the ledger storage root."""

from __future__ import annotations

import argparse
from pathlib import Path

import yaml

from xenon import main as main_mod


def _args(workflow_path: str | None) -> argparse.Namespace:
    return argparse.Namespace(workflow_path=workflow_path)


def test_view_reports_the_env_override(monkeypatch, capsys, tmp_path: Path) -> None:
    monkeypatch.setenv("XENON_LEDGER_DIR", str(tmp_path))

    code = main_mod._cmd_ledger_dir(_args(None))

    out = capsys.readouterr().out
    assert code == 0
    # Rich soft-wraps long lines on non-terminal streams; strip the wraps so
    # the path assertion compares against the raw text, not the layout.
    assert str(tmp_path) in out.replace("\n", "")
    assert "XENON_LEDGER_DIR" in out


def test_set_writes_only_paths_ledger_dir(monkeypatch, tmp_path: Path) -> None:
    import xenon.repl.system_config as system_config

    config_file = tmp_path / "config.yaml"
    monkeypatch.setattr(system_config, "CONFIG_PATH", config_file)
    monkeypatch.delenv("XENON_LEDGER_DIR", raising=False)

    code = main_mod._cmd_ledger_dir(_args(str(tmp_path / "ledger")))

    assert code == 0
    data = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    assert data == {"paths": {"ledger_dir": str(tmp_path / "ledger")}}


def test_set_preserves_other_config_keys(monkeypatch, tmp_path: Path) -> None:
    import xenon.repl.system_config as system_config

    config_file = tmp_path / "config.yaml"
    config_file.write_text(
        "paths:\n  cache: /tmp/cache\ninteraction:\n  assume_yes: true\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(system_config, "CONFIG_PATH", config_file)
    monkeypatch.delenv("XENON_LEDGER_DIR", raising=False)

    code = main_mod._cmd_ledger_dir(_args(str(tmp_path / "ledger")))

    assert code == 0
    data = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    assert data["paths"]["cache"] == "/tmp/cache"
    assert data["paths"]["ledger_dir"] == str(tmp_path / "ledger")
    assert data["interaction"]["assume_yes"] is True


def test_set_requires_an_absolute_path(monkeypatch, capsys, tmp_path: Path) -> None:
    import xenon.repl.system_config as system_config

    config_file = tmp_path / "config.yaml"
    monkeypatch.setattr(system_config, "CONFIG_PATH", config_file)

    code = main_mod._cmd_ledger_dir(_args("relative/path"))

    assert code == 2
    assert not config_file.exists()


def test_set_refuses_to_clobber_a_malformed_config(monkeypatch, tmp_path: Path) -> None:
    import xenon.repl.system_config as system_config

    config_file = tmp_path / "config.yaml"
    config_file.write_text("not: [valid: yaml\n  broken", encoding="utf-8")
    monkeypatch.setattr(system_config, "CONFIG_PATH", config_file)

    code = main_mod._cmd_ledger_dir(_args(str(tmp_path / "ledger")))

    assert code == 1
    assert config_file.read_text(encoding="utf-8").startswith("not: [valid")
