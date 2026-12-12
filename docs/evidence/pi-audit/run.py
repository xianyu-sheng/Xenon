"""Reproduce the Pi audit, end to end.

This audits one real Pi trajectory (``astropy__astropy-7746``, from
`melissapan/harnesstax <https://huggingface.co/datasets/melissapan/harnesstax>`_)
against the astropy repo.  The script re-runs that audit deterministically:

  1. fetch astropy at the base commit the session started from,
  2. apply the model's patch to the worktree (uncommitted),
  3. run ``xenon audit-external``,
  4. assert the verdict.

Pi publishes two shapes — the session file and the ``agent/stdout.raw`` stream.
harnesstax stores the stream, whose tool calls live in ``tool_execution_start``
records with container-absolute paths (``/testbed/...``).  Xenon reads both, maps
the container root back onto the workspace, and reports:

Expected verdict (exit 0 == reproduced):

  * ``astropy/wcs/wcs.py``            -> bound  (the edit landed)
  * ``astropy/wcs/tests/test_wcs.py`` -> bound  (the test landed)

The audit is model-free and key-free: no API calls, pure git + JSONL diffing.
Anyone running this on any machine gets the same verdict.

Usage::

    pip install xenon-harness
    python docs/evidence/pi-audit/run.py           # fresh temp clone
    python docs/evidence/pi-audit/run.py --keep    # keep the clone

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

REPO_URL = "https://github.com/astropy/astropy"
BASE_SHA = "d5bd3f68bb6d5ce3a61bdce9883ee750d1afade5"
INSTANCE = "astropy__astropy-7746"

HERE = Path(__file__).resolve().parent
TRAJECTORY = HERE / f"{INSTANCE}.trajectory.jsonl"
PATCH = HERE / f"{INSTANCE}.patch"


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
    ``<repo>/docs/evidence/pi-audit``, so the repo root is two levels up and we
    put it on ``PYTHONPATH`` so the checked-out source runs untouched.
    """
    exe = shutil.which("xenon")
    if exe:
        return [exe], None
    root = HERE.parents[2]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(root) + os.pathsep + env.get("PYTHONPATH", "")
    return [sys.executable, "-m", "xenon"], env


def fetch_astropy(dest: Path) -> None:
    """astropy at exactly ``BASE_SHA``, as fast as git will allow."""
    dest.mkdir(parents=True, exist_ok=True)
    sh("git", "init", "-q", str(dest))
    sh("git", "-C", str(dest), "remote", "add", "origin", REPO_URL)
    # Single-commit fetch works on GitHub; fall back to a full fetch if it refuses.
    shallow = sh(
        "git", "-C", str(dest), "fetch", "--depth", "1", "-q", "origin", BASE_SHA,
        check=False,
    )
    if shallow.returncode != 0:
        sh("git", "-C", str(dest), "fetch", "-q", "origin", BASE_SHA)
    sh("git", "-C", str(dest), "checkout", "-q", "--detach", "FETCH_HEAD")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--workspace",
        type=Path,
        default=None,
        help="existing astropy clone (must already be clean and at BASE_SHA)",
    )
    parser.add_argument(
        "--keep",
        action="store_true",
        help="keep the cloned repo instead of deleting it",
    )
    args = parser.parse_args()

    for fixture in (TRAJECTORY, PATCH):
        if not fixture.is_file():
            raise SystemExit(f"missing fixture: {fixture}")

    workspace = args.workspace
    cleanup = workspace is None and not args.keep
    if workspace is None:
        workspace = Path(tempfile.mkdtemp(prefix="xenon-pi-"))
        fetch_astropy(workspace)

    try:
        # The model's patch, applied to the worktree but NOT committed -- exactly
        # the state an agent leaves before it commits.  `audit-external --base`
        # must still see it, because an uncommitted edit is still an edit.
        sh("git", "-C", str(workspace), "apply", "--whitespace=nowarn", str(PATCH))

        out_dir = Path(tempfile.mkdtemp(prefix="xenon-audit-"))
        cli_argv, cli_env = xenon_cli()
        sh(
            *cli_argv,
            "audit-external",
            str(TRAJECTORY),
            "--workspace", str(workspace),
            "--base", BASE_SHA,
            "--agent", "pi",
            "--json",
            "--out", str(out_dir),
            env=cli_env,
        )

        report_path = out_dir / f"{INSTANCE}.trajectory.audit.json"
        report = json.loads(report_path.read_text(encoding="utf-8"))

        claims = report["claims"]
        bound = [c for c in claims if c["status"] == "bound"]
        contradicted = [c for c in claims if c["status"] == "contradicted"]
        out_of_scope = [c for c in claims if c["status"] == "out_of_scope"]

        ok = (
            sorted(c["target"] for c in bound)
            == ["astropy/wcs/tests/test_wcs.py", "astropy/wcs/wcs.py"]
            and contradicted == []
            and out_of_scope == []
            and report["status"]["evidence_status"] == "verified"
        )

        print("=== Pi audit reproduced ===")
        print(f"workspace: {workspace}")
        print(f"base:      {BASE_SHA}")
        print(f"verdict:   {report['status']['evidence_status']}")
        print()
        for claim in sorted(claims, key=lambda c: (c["status"], c["target"])):
            print(f"  {claim['status']:<13} {claim['target']}")
        print()
        print(f"JSON report: {report_path}")

        if not ok:
            print(
                "\nFAIL: verdict does not match the recorded audit (something changed).",
                file=sys.stderr,
            )
            return 1
        print("\nPASS: reproduced (2 bound, 0 contradicted, 0 out_of_scope).")
        return 0
    finally:
        if cleanup:
            shutil.rmtree(workspace, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
