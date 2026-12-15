"""GitHub job summary for PR path claims. Only the base installs the reviewer."""

import html
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from run import audit


def declaration(body):
    lines = body.splitlines()
    starts = [i for i, line in enumerate(lines) if line.strip() == "```xenon-paths"]
    if not starts:
        return []
    if len(starts) != 1:
        raise ValueError("Use one xenon-paths block")
    paths = []
    for line in lines[starts[0] + 1 :]:
        name = line.strip()
        if name == "```":
            return paths
        if not name:
            continue
        if (
            not name.isprintable()
            or len(name) > 512
            or "\\" in name
            or any(p in ("", ".", "..") for p in name.split("/"))
            or name in paths
            or len(paths) >= 100
        ):
            raise ValueError("Use up to 100 unique relative Git paths")
        paths.append(name)
    raise ValueError("Close the xenon-paths block")


def inspect(root, event):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root).decode("utf-8")

    pr = event.get("pull_request")
    if pr:
        head = pr["head"]["sha"]
        target = pr["base"]["sha"]
        paths = declaration(pr.get("body") or "")
        source = "PR description"
    else:
        sample = event["inputs"]["sample"]
        row = json.loads(
            Path(__file__).with_name("results.json").read_text(encoding="utf-8")
        )[{"532": 0, "533": 1}[sample]]
        head, target, paths = row["head"], row["base"], row["declared"]
        source = "Historical maintainer sample"
    if not all(re.fullmatch("[0-9a-f]{40}", x) for x in (head, target)):
        raise ValueError("Expected full Git revisions")
    if git("rev-parse", "HEAD").strip() != head:
        raise ValueError("PR changed during review")
    base = git("merge-base", target, head).strip()
    if paths:
        report = audit(root, base, head, paths)
    else:
        names = git("diff", "--no-renames", "--name-only", "-z", base, head, "--")
        report = dict(
            head=head,
            base=base,
            changed=names.rstrip("\0").split("\0") if names else [],
            declared=[],
            paths_agree=None,
            answer_verified=False,
            scope="file_path",
        )
    return dict(report, source=source, target=target)


def summary(report):
    title = {
        None: "Unverified · no declaration",
        True: "Declared paths match",
        False: "Review required · path discrepancy",
    }[report["paths_agree"]]
    lines = [
        f"## Xenon Review · {title}",
        "",
        f"Source: {report['source']} · merge base `{report['base']}` · head `{report['head']}`",
        "",
        "File paths only. Content, behavior, authorship and answer remain unverified.",
        "",
    ]
    if report["paths_agree"] is None:
        lines.append(
            "Add a `xenon-paths` fenced block to the PR description, one repository-relative path per line. Editing the description reruns this check."
        )
    else:
        lines.append(f"MCP path verdict: **{report['mcp_verdict']}**")
    for key in ("changed", "missing", "undeclared"):
        names = report.get(key, [])
        if names:
            preview = "\n".join(
                json.dumps(p, ensure_ascii=False)[:240] for p in names[:20]
            )
            lines.extend(
                [
                    "",
                    f"**{key} ({len(names)}, first 20 at most)**",
                    "",
                    "<pre>" + html.escape(preview) + "</pre>",
                ]
            )
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    output = Path(os.environ["GITHUB_STEP_SUMMARY"])
    try:
        result = inspect(
            Path(sys.argv[1]).resolve(),
            json.loads(
                Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8")
            ),
        )
        Path("xenon-review.json").write_text(
            json.dumps(result, indent=2) + "\n", encoding="utf-8"
        )
        output.write_text(summary(result), encoding="utf-8")
    except Exception:
        output.write_text(
            "## Xenon Review · unavailable\n\nCheck the path block, revisions and workflow logs. No verification granted.\n",
            encoding="utf-8",
        )
        raise
    if result["paths_agree"] is None:
        print("::warning::No xenon-paths declaration. Inventory only, no verification.")
    raise SystemExit(int(result["paths_agree"] is False))
