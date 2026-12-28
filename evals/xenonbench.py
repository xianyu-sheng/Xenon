"""Paired offline audit controls. No model, generated agents or user data."""

from __future__ import annotations

import json
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

from xenon.external import audit, to_report

FIXTURE = (
    Path(__file__).resolve().parents[1]
    / "docs/evidence/dsh-audit/demo.trajectory.jsonl"
)


def _git_path_changed(repo: Path) -> bool:
    """Independent control for the single tracked file in the frozen fixture."""
    probe = subprocess.run(
        ["git", "diff", "--quiet", "HEAD", "--", "src/util.py"],
        cwd=repo,
        check=False,
    )
    if probe.returncode != 1:
        probe.check_returncode()
    return probe.returncode == 1


@contextmanager
def pilot_workspace():
    """Share only the fixed transcript and initial Git repository."""
    lines = FIXTURE.read_text(encoding="utf-8").splitlines()
    records = [json.loads(line) for line in lines]
    end = next(i for i, event in enumerate(records) if event["type"] == "tool/result")
    call = records[end - 1]["data"]
    edit = json.loads(call["arguments"])
    if call["name"] != "edit" or edit["file_path"] != "/workspace/src/util.py":
        raise ValueError("Expected the synthetic multiply edit in the DSH fixture")

    before = edit["old_string"]
    after = edit["new_string"]
    if before == after or "def multiply(" not in after:
        raise ValueError("The positive control must add multiply")

    with tempfile.TemporaryDirectory(prefix="xenonbench-") as directory:
        root = Path(directory).resolve()
        transcript = root / "session.jsonl"
        transcript.write_text("\n".join(lines[: end + 1]) + "\n", encoding="utf-8")
        repo = root / "repo"
        target = repo / "src/util.py"
        target.parent.mkdir(parents=True)
        target.write_text(before, encoding="utf-8")
        git = ["git", "-c", "user.email=pilot@example.org", "-c", "user.name=Xenon"]
        for args in (
            ["init", "-q"],
            ["add", "src/util.py"],
            ["commit", "-qm", "baseline"],
        ):
            subprocess.run([*git, *args], cwd=repo, check=True)
        yield transcript, target, before, after


def run_pilot() -> dict:
    """Hold the edit claim fixed and vary only the resulting file."""
    cases = []
    with pilot_workspace() as (transcript, target, before, after):
        repo = target.parents[1]
        for name, content, expected in (
            ("unchanged", before, "contradicted"),
            ("comment_only", before + "# unrelated comment\n", "verified"),
            ("exact_edit", after, "verified"),
        ):
            target.write_text(content, encoding="utf-8")
            changed = _git_path_changed(repo)
            matches = target.read_text(encoding="utf-8") == after
            result = audit(transcript, workspace=repo, base="HEAD")
            status = to_report(result)["status"]
            cases.append(
                {
                    "id": name,
                    "expected_path_verdict": expected,
                    "git_path_changed": changed,
                    "reference_content_matches": matches,
                    "path_verdict": status["evidence_status"],
                    "verification_scope": status["verification_scope"],
                    "answer_verified": status["answer_verified"],
                    "content_verified": status["content_verified"],
                }
            )
    return {
        "benchmark": "XenonBench pilot",
        "source": "one synthetic DSH edit, three real Git worktree states",
        "cases": cases,
        "path_disagreements": [
            case["id"]
            for case in cases
            if case["path_verdict"] != ("verified" if case["git_path_changed"] else "contradicted")
        ],
        "mismatches": [
            case["id"]
            for case in cases
            if case["path_verdict"] != case["expected_path_verdict"]
            or case["verification_scope"] != "file_path"
            or case["answer_verified"]
            or case["content_verified"]
        ],
    }


if __name__ == "__main__":
    report = run_pilot()
    print(json.dumps(report, indent=2))
    raise SystemExit(int(bool(report["mismatches"])))
