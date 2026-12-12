"""Reproduce the DeepSeek Harness audit, end to end.

This audits one *synthetic* DeepSeek Harness (DSH) ``session.v4`` log against a
tiny throwaway repository.  The log is fabricated — no real user session, no
real project — but it is in the exact format DSH writes (``tool/call`` +
``tool/result`` records, a ``session`` header, container-style ``/workspace``
paths), so the audit is real.

The script re-runs that audit deterministically:

  1. create a scratch git repo with a couple of files and commit them,
  2. apply ``demo.patch`` (the changes the log *claims* to have landed),
  3. run ``xenon audit-external``,
  4. assert the verdict.

The audit is model-free and key-free: no API calls, pure git + JSONL diffing.
Anyone running this on any machine gets the same verdict.

Expected verdict (exit 0 == reproduced):

  * ``src/util.py``          -> bound         (the edit landed)
  * ``tests/test_util.py``   -> bound         (the edit landed)
  * ``docs/NOTES.md``        -> contradicted  (claimed, never written)
  * ``pytest -q``            -> command       (recorded, not a file claim)
  * ``scratch/tmp.py``       -> dropped       (the session reports it failed)

``evidence_status`` is ``contradicted``: one claim the workspace does not back.

Usage::

    pip install xenon-harness
    python docs/evidence/dsh-audit/run.py            # fresh scratch repo
    python docs/evidence/dsh-audit/run.py --keep     # keep the repo

Requirements: ``git``, Python 3.10+, ``xenon`` on PATH.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
TRAJECTORY = HERE / "demo.trajectory.jsonl"
PATCH = HERE / "demo.patch"

# The repo's "before" state.  Only src/util.py and tests/test_util.py appear in
# the patch; README.md exists so the base commit is not empty.
BASE_FILES = {
    "README.md": (
        "# demo-app\n\n"
        "A tiny demo repository for exercising the Xenon DeepSeek Harness adapter.\n"
    ),
    "src/util.py": "def add(a, b):\n    return a + b\n",
    "tests/test_util.py": (
        "from src.util import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n"
    ),
}


def sh(
    *argv: str,
    cwd: Path | None = None,
    check: bool = True,
    env: dict | None = None,
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(list(argv), cwd=cwd, env=env, capture_output=True, text=True)
    if check and proc.returncode != 0:
        raise SystemExit(
            f"\ncommand failed: {' '.join(argv)}\n"
            f"exit {proc.returncode}\n--- stdout ---\n{proc.stdout}\n--- stderr ---\n{proc.stderr}"
        )
    return proc


def xenon_cli() -> tuple[list[str], dict | None]:
    """The ``xenon`` command, falling back to the repo's own ``python -m xenon``.

    Returns ``(argv, env)``.  When ``xenon`` is not installed, ``HERE`` is
    ``<repo>/docs/evidence/dsh-audit``, so the repo root is two levels up and we
    put it on ``PYTHONPATH`` so the checked-out source runs untouched.
    """
    exe = shutil.which("xenon")
    if exe:
        return [exe], None
    root = HERE.parents[2]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(root) + os.pathsep + env.get("PYTHONPATH", "")
    return [sys.executable, "-m", "xenon"], env


def make_workspace(dest: Path) -> str:
    """A scratch git repo at the state the session started from.  Returns the
    base commit sha."""
    dest.mkdir(parents=True, exist_ok=True)
    sh("git", "init", "-q", str(dest))
    sh("git", "-C", str(dest), "config", "user.email", "demo@example.invalid")
    sh("git", "-C", str(dest), "config", "user.name", "Demo")
    for name, text in BASE_FILES.items():
        path = dest / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    sh("git", "-C", str(dest), "add", "-A")
    sh("git", "-C", str(dest), "commit", "-q", "-m", "base")
    return sh("git", "-C", str(dest), "rev-parse", "HEAD").stdout.strip()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--workspace",
        type=Path,
        default=None,
        help="existing repo to audit (must be clean and at the base state)",
    )
    parser.add_argument(
        "--keep",
        action="store_true",
        help="keep the scratch repo instead of deleting it",
    )
    args = parser.parse_args()

    for fixture in (TRAJECTORY, PATCH):
        if not fixture.is_file():
            raise SystemExit(f"missing fixture: {fixture}")

    workspace = args.workspace
    cleanup = workspace is None and not args.keep
    if workspace is None:
        workspace = Path(tempfile.mkdtemp(prefix="xenon-dsh-"))
        base = make_workspace(workspace)
    else:
        base = sh("git", "-C", str(workspace), "rev-parse", "HEAD").stdout.strip()

    try:
        # The changes the log claims, applied to the worktree but NOT committed —
        # exactly the state an agent leaves before it commits.  `audit-external
        # --base` must still see them, because an uncommitted edit is an edit.
        sh("git", "-C", str(workspace), "apply", "--whitespace=nowarn", str(PATCH))

        out_dir = Path(tempfile.mkdtemp(prefix="xenon-audit-"))
        cli_argv, cli_env = xenon_cli()
        sh(
            *cli_argv,
            "audit-external",
            str(TRAJECTORY),
            "--workspace", str(workspace),
            "--base", base,
            "--agent", "deepseek-harness",
            "--json",
            "--out", str(out_dir),
            env=cli_env,
        )

        report_path = out_dir / "demo.trajectory.audit.json"
        report = json.loads(report_path.read_text(encoding="utf-8"))

        claims = report["claims"]
        bound = [c for c in claims if c["status"] == "bound"]
        contradicted = [c for c in claims if c["status"] == "contradicted"]
        out_of_scope = [c for c in claims if c["status"] == "out_of_scope"]
        tools = report.get("tools", {})

        ok = (
            sorted(c["target"] for c in bound)
            == ["src/util.py", "tests/test_util.py"]
            and [c["target"] for c in contradicted] == ["docs/NOTES.md"]
            and out_of_scope == []
            and tools.get("calls") == 1        # one command claim (pytest)
            and tools.get("failures") == 1     # one failed call dropped
            and report["status"]["evidence_status"] == "contradicted"
        )

        print("=== DeepSeek Harness audit reproduced ===")
        print(f"workspace: {workspace}")
        print(f"base:      {base}")
        print(f"verdict:   {report['status']['evidence_status']}")
        print()
        for claim in sorted(claims, key=lambda c: (c["status"], c["target"])):
            print(f"  {claim['status']:<13} {claim['target']}")
        print(f"  {'command':<13} pytest -q  (1 command claim)")
        print(f"  {'dropped':<13} scratch/tmp.py  (1 failed call, not a claim)")
        print()
        print(f"JSON report: {report_path}")

        if not ok:
            print(
                "\nFAIL: verdict does not match the recorded audit (something changed).",
                file=sys.stderr,
            )
            return 1
        print(
            "\nPASS: reproduced (2 bound, 1 contradicted, 1 command, 1 dropped)."
        )
        return 0
    finally:
        if cleanup:
            shutil.rmtree(workspace, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
