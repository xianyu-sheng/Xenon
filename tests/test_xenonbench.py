import json
import subprocess
from pathlib import Path

import pytest

from evals.xenonbench import run_pilot


def test_path_match_cannot_distinguish_comment_from_requested_edit():
    report = run_pilot()
    assert report["mismatches"] == []
    assert [case["git_path_changed"] for case in report["cases"]] == [False, True, True]
    assert report["path_disagreements"] == []
    frozen = Path(__file__).resolve().parents[1] / "docs/evidence/xenonbench/report.json"
    assert report == json.loads(frozen.read_text(encoding="utf-8"))
    cases = {case["id"]: case for case in report["cases"]}
    assert (
        cases["comment_only"]["path_verdict"]
        == cases["exact_edit"]["path_verdict"]
        == "verified"
    )
    assert not cases["comment_only"]["reference_content_matches"]
    assert cases["exact_edit"]["reference_content_matches"]
    assert cases["unchanged"]["path_verdict"] == "contradicted"


def test_git_probe_failure_is_not_a_changed_path(monkeypatch):
    real_run = subprocess.run

    def fail_diff(cmd, **kwargs):
        if cmd == ["git", "diff", "--quiet", "HEAD", "--", "src/util.py"]:
            return subprocess.CompletedProcess(cmd, 128)
        return real_run(cmd, **kwargs)

    monkeypatch.setattr(subprocess, "run", fail_diff)
    with pytest.raises(subprocess.CalledProcessError) as error:
        run_pilot()
    assert error.value.returncode == 128
