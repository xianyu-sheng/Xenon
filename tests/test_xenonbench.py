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
    frozen = (
        Path(__file__).resolve().parents[1] / "docs/evidence/xenonbench/report.json"
    )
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


def test_same_final_file_does_not_identify_task_history():
    from evals.xenonbench_history import run_history

    report = run_history()
    assert report["mismatches"] == []
    cases = {case["id"]: case for case in report["cases"]}
    for name, added in (
        ("already_dirty", False),
        ("added", True),
        ("other_actor", True),
        ("late_start", None),
    ):
        case = cases[name]
        assert case["final_matches"] and case["git_path_changed"]
        assert case["path_verdict"] == "verified"
        assert case["observed"]["net_added"] is added
    assert cases["late_start"]["checkpoint"] == cases["already_dirty"]["checkpoint"]
    assert cases["other_actor"]["reported_actors"] == ["Editor"]
    reverted = cases["reverted"]
    assert not reverted["git_path_changed"]
    assert reverted["path_verdict"] == "contradicted"
    assert reverted["checkpoint"]["present_at_sequences"] == [2]
    frozen = (
        Path(__file__).resolve().parents[1] / "docs/evidence/xenonbench/history.json"
    )
    assert report == json.loads(frozen.read_text(encoding="utf-8"))


def test_checkpoint_replay_cannot_distinguish_missed_edit_from_no_edit():
    from evals.xenonbench_sampling import run_sampling

    report = run_sampling()
    assert report["mismatches"] == []
    never, missed, sampled = report["cases"]
    assert never["fixture_hits"] == []
    assert missed["fixture_hits"] == sampled["fixture_hits"] == [2]
    assert never["replay"] == missed["replay"]
    assert missed["replay"]["ever_present"] is None
    assert sampled["replay"]["ever_present"] is True
    assert sampled["replay"]["changes"] == ["add", "delete"]
    assert all(case["replay"]["present_now"] is False for case in report["cases"])
    frozen = (
        Path(__file__).resolve().parents[1] / "docs/evidence/xenonbench/sampling.json"
    )
    assert report == json.loads(frozen.read_text(encoding="utf-8"))
