"""Exercise the Actions entry point with a local PR, without GitHub credentials."""

import json
import os
import subprocess
import sys
from pathlib import Path

from tests.platform_utils import git, init_git

ROOT = Path(__file__).resolve().parents[1]


def test_pr_review_requires_independent_scope(tmp_path):
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    init_git(candidate)
    git(candidate, "commit", "--allow-empty", "-qm", "base")
    base = git(candidate, "rev-parse", "HEAD").stdout.strip()
    (candidate / "a.py").write_text("raise AssertionError\n", encoding="utf-8")
    git(candidate, "add", "a.py")
    git(candidate, "commit", "-qm", "change")
    head = git(candidate, "rev-parse", "HEAD").stdout.strip()
    template = (ROOT / ".github/PULL_REQUEST_TEMPLATE.md").read_text(encoding="utf-8")

    def review(names, code, sha=head):
        body = "中文说明\n" + template.replace(
            "xenon-paths\n", f"xenon-paths\n{names}\n"
        )
        event = {
            "pull_request": {"base": {"sha": base}, "head": {"sha": sha}, "body": body}
        }
        path = tmp_path / "event.json"
        path.write_text(json.dumps(event, ensure_ascii=False), encoding="utf-8")
        summary = tmp_path / "summary"
        report = tmp_path / "xenon-review.json"
        report.unlink(missing_ok=True)
        process = subprocess.run(
            [sys.executable, ROOT / "docs/evidence/pr-audit/review.py", candidate],
            cwd=tmp_path,
            env=dict(
                os.environ,
                LC_ALL="C",
                PYTHONUTF8="0",
                PYTHONCOERCECLOCALE="0",
                GITHUB_EVENT_PATH=str(path),
                GITHUB_STEP_SUMMARY=str(summary),
            ),
            capture_output=True,
            timeout=60,
        )
        assert process.returncode == code, process.stderr
        message = summary.read_text(encoding="utf-8")
        assert message.startswith("## Xenon Review · ")
        if not report.exists():
            assert "unavailable" in message
            return None
        data = json.loads(report.read_text(encoding="utf-8"))
        assert data["answer_verified"] is False
        return data

    assert review("", 0)["paths_agree"] is None
    assert review("a.py", 0)["paths_agree"] is True
    mismatch = review("other.py", 1)
    assert mismatch["missing"] == ["other.py"]
    assert mismatch["undeclared"] == ["a.py"]
    assert review("../a.py", 1) is None
    assert review("a.py", 1, sha=base) is None
