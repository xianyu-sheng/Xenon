"""Recheck pinned historical paths and path-preserving controls. Never run PR code."""

import json
import subprocess
import tempfile
from pathlib import Path

from review import inspect


def compare(root, sample):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root, text=True).strip()

    def review(head, paths):
        body = "\n".join(["```xenon-paths", *paths, "```"]) if paths else ""
        event = {
            "pull_request": {"base": {"sha": base}, "head": {"sha": head}, "body": body}
        }
        result = inspect(root, event)
        if (
            result["base"] != base
            or result["scope"] != "file_path"
            or result["answer_verified"]
        ):
            raise ValueError("Unexpected base or verification scope")
        if paths and "absent-control.txt" in paths:
            if result["missing"] != ["absent-control.txt"]:
                raise ValueError("Review did not identify the missing path")
        if sorted(result["changed"]) != sorted(sample["changed"]):
            raise ValueError("Control no longer has the historical path set")
        return result["paths_agree"]

    base, head, paths = sample["base"], sample["head"], sample["declared"]
    git("checkout", "--quiet", "--detach", head)
    results = {
        "no_block": review(head, []),
        "maintainer_paths": review(head, paths),
        "extra_claim": review(head, [*paths, "absent-control.txt"]),
    }
    git("checkout", "--quiet", "--detach", base)
    if "xenon/report.py" in paths:
        # Keep the old implementation and the PR's new regression test.
        git("checkout", head, "--", "tests/test_delivery_report.py")
        control = "xenon/report.py"
    else:
        # Leave the old tests intact without adding the requested checks.
        control = "tests/test_mcp_server.py"
    with (root / control).open("ab") as stream:
        stream.write(b"\n# synthetic control\n")
    git("add", "--", control)
    git(
        "-c",
        "user.name=Control",
        "-c",
        "user.email=control@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "Synthetic control",
    )
    results["incomplete_same_paths"] = review(git("rev-parse", "HEAD"), paths)
    if results != dict(
        no_block=None,
        maintainer_paths=True,
        extra_claim=False,
        incomplete_same_paths=True,
    ):
        raise ValueError(results)
    return {"head": head, "paths_agree": results}


def replay(filename, compare_case):
    here = Path(__file__).resolve().parent
    samples = json.loads((here / filename).read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "repo"
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        revisions = sorted({row[key] for row in samples for key in ("base", "head")})
        subprocess.run(
            [
                "git",
                "fetch",
                "-q",
                "--update-shallow",
                "--no-tags",
                str(here.parents[2]),
                *revisions,
            ],
            cwd=repo,
            check=True,
        )
        return [compare_case(repo, row) for row in samples]


if __name__ == "__main__":
    print(json.dumps(replay("results.json", compare), indent=2))
