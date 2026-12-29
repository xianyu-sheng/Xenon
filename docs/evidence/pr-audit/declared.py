"""Replay frozen contributor declarations using trusted Review and a separate Git diff."""

import json
import subprocess

from controls import replay
from review import inspect


def compare(root, row):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root)

    head, base = row["head"], row["base"]
    git("checkout", "--quiet", "--detach", head)
    ancestor = git("merge-base", base, head).decode().strip()
    if ancestor != row["merge_base"]:
        raise ValueError(f"Unexpected merge base for #{row['pr']}")
    diff = git("diff", "--no-renames", "--name-only", "-z", ancestor, head, "--")
    changed = set(diff.decode().split("\0")) - {""}

    def check(paths, expected_gap):
        body = "\n".join(["```xenon-paths", *paths, "```"])
        event = {"base": {"sha": base}, "head": {"sha": head}, "body": body}
        report = inspect(root, {"pull_request": event})
        expected = {
            "base": ancestor,
            "changed": sorted(changed),
            "declared": sorted(paths),
            "missing": [],
            "undeclared": expected_gap,
            "paths_agree": changed == set(paths),
            "scope": "file_path",
            "answer_verified": False,
        }
        if any(report[key] != value for key, value in expected.items()):
            raise ValueError(report)
        return {
            key: report[key]
            for key in ("paths_agree", "undeclared", "mcp_verdict", "answer_verified")
        }

    result = {
        "pr": row["pr"],
        "paths": len(changed),
        "final": check(row["declared"], []),
    }
    if row["pr"] == 564:
        result["previous"] = check(row["previous_declared"], ["xenon/ledger/store.py"])
    return result


if __name__ == "__main__":
    print(json.dumps(replay("declarations.json", compare), indent=2))
