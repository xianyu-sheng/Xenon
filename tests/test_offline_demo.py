import json
import subprocess
import sys
from pathlib import Path

from xenon.demo import run_demo


def test_demo_cli_uses_temporary_workspace():
    output = subprocess.check_output([sys.executable, "-m", "xenon", "demo", "--json"])
    report = json.loads(output)
    assert report["synthetic"]
    assert report["status"]["evidence_status"] == "contradicted"
    assert not report["status"]["answer_verified"]
    assert report["delivery"]["unverified_paths"] == ["CHANGELOG.md"]
    assert report["commands_not_verified"] == ["pytest -q"]
    assert not Path(report["task"]["workspace"]).exists()


def test_demo_renders_limits(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert run_demo() == 0
    text = capsys.readouterr().out
    assert "CHANGELOG.md" in text and "未核实执行结果" in text
    assert not list(tmp_path.iterdir())
