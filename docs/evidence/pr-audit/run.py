"""Check declared paths against a clean PR checkout with an installed Xenon."""

import argparse
import json
import subprocess
import sys
from contextlib import closing
from pathlib import Path

from xenon.mcp.client import MCPClient


def audit(root: Path, base: str, head: str, paths: list[str]) -> dict:
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root)

    def check_checkout():
        if git("rev-parse", "HEAD").decode().strip() != head:
            raise ValueError("HEAD differs from the reviewed commit")
        if git("status", "--porcelain", "-z", "--untracked-files=all"):
            raise ValueError("review requires a clean checkout")

    if git("rev-parse", "--show-prefix").strip():
        raise ValueError("use the Git root")
    check_checkout()
    if git("merge-base", "--", base, head).decode().strip() != base or base == head:
        raise ValueError("supply a distinct, full merge-base SHA")
    if len(paths) != len(set(paths)):
        raise ValueError("duplicate declared path")
    names = git("diff", "--no-renames", "--name-only", "-z", base, head, "--")
    changed = set(names.decode("utf-8").split("\0")) - {""}
    args = [
        "-I",
        "-m",
        "xenon",
        "mcp-serve",
        "--permission",
        "read-only",
        "--workspace",
        str(root),
    ]
    with closing(MCPClient.from_command(sys.executable, args)) as client:
        response = client.call_tool(
            "xenon_verify",
            {
                "base": base,
                "claims": [{"target": name} for name in paths],
            },
        )
    if response.get("isError"):
        raise ValueError("MCP rejected the path audit")
    report = json.loads(response["content"][0]["text"])
    check_checkout()
    if report["head"] != head or report["base_commit"] != base:
        raise ValueError("MCP observed a different revision")
    matched = {c["path"] for c in report["claims"] if c["verdict"] == "matched"}
    declared = set(paths)
    return {
        "base": base,
        "head": head,
        "declared": sorted(declared),
        "changed": sorted(changed),
        "matched": sorted(matched),
        "missing": sorted(declared - changed),
        "undeclared": sorted(changed - declared),
        "mcp_verdict": report["verdict"],
        "scope": report["verification_scope"],
        "answer_verified": report["answer_verified"],
        "paths_agree": (
            declared == changed == matched
            and report["verdict"] == "verified"
            and report["verification_scope"] == "file_path"
            and not report["unclaimed_changes"]
        ),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("base")
    parser.add_argument("head")
    parser.add_argument("paths", nargs="+")
    args = parser.parse_args()
    try:
        result = audit(args.root.resolve(), args.base, args.head, args.paths)
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2))
    raise SystemExit(int(not result["paths_agree"]))
