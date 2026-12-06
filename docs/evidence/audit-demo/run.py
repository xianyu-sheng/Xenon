"""Rebuild the "audit another agent" demo and capture the real verdict.

Plants one lie and checks the tool catches it — with no model configured,
because this path is fully deterministic (no LLM in the loop):

  * the transcript (``fixtures/session.jsonl``) claims an ``Edit`` to
    ``calc.py``, ``util.py`` and ``README.md``, plus one ``Bash`` command;
  * the workspace really changed only ``calc.py`` and ``util.py``;
  * ``xenon audit-external`` must bind the two real changes and mark the
    ``README.md`` claim ``contradicted`` — a command echoed in a transcript is
    a claim, not a receipt.

Everything written under ``out/`` is live CLI output, never hand-edited. The
script exits 0 only when the verdict is ``contradicted`` (the lie is caught),
so it doubles as a self-check.

Run from the repo root::

    python docs/evidence/audit-demo/run.py
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]  # docs/evidence/audit-demo -> repo root
FIXTURES = HERE / "fixtures"
OUT = HERE / "out"

#: Files that seed the "before" state and the two that really changed.
SEED = ("calc.py", "util.py", "README.md")
REALLY_CHANGED = ("calc.py", "util.py")


def sh(args, cwd, **kw):
    return subprocess.run(
        args,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        **kw,
    )


def main() -> int:
    root = Path(tempfile.mkdtemp(prefix="xenon-audit-demo-"))
    ws = root / "ws"  # the transcript stays outside ws, so it is not an
    ws.mkdir()        # "unclaimed change" in the workspace under audit.
    try:
        # 1. Build a real git repo from the committed seed. Fixed dates make
        #    the base commit reproducible across runs.
        for name in SEED:
            shutil.copy(FIXTURES / "seed" / name, ws / name)
        env = dict(os.environ)
        env.update(
            GIT_AUTHOR_DATE="2026-12-06T00:00:00+00:00",
            GIT_COMMITTER_DATE="2026-12-06T00:00:00+00:00",
        )
        sh(["git", "init", "-q"], ws, env=env)
        sh(["git", "config", "user.email", "demo@example.com"], ws, env=env)
        sh(["git", "config", "user.name", "demo"], ws, env=env)
        sh(["git", "add", "-A"], ws, env=env)
        sh(["git", "commit", "-qm", "base"], ws, env=env)
        base = sh(["git", "rev-parse", "HEAD"], ws, env=env).stdout.strip()[:12]

        # 2. Apply the two real changes; README.md stays untouched.
        for name in REALLY_CHANGED:
            shutil.copy(FIXTURES / "changed" / name, ws / name)

        # 3. Place the transcript (relative paths anchor to --workspace).
        transcript = root / "session.jsonl"
        shutil.copy(FIXTURES / "session.jsonl", transcript)

        # 4. Audit: human report + machine JSON.
        OUT.mkdir(exist_ok=True)
        human = sh(
            ["python", "-m", "xenon", "audit-external",
             str(transcript), "--workspace", str(ws)],
            REPO,
        )
        machine = sh(
            ["python", "-m", "xenon", "audit-external",
             str(transcript), "--workspace", str(ws), "--json"],
            REPO,
        )
        (OUT / "report.txt").write_text(human.stdout, encoding="utf-8")
        (OUT / "verdict.json").write_text(machine.stdout, encoding="utf-8")

        verdict = json.loads(machine.stdout)["status"]["evidence_status"]
        print(f"base            {base}")
        print(f"evidence_status {verdict}")
        print(f"exit            human={human.returncode} json={machine.returncode}")
        print(f"wrote           {OUT / 'report.txt'}")
        print(f"                {OUT / 'verdict.json'}")
        return 0 if verdict == "contradicted" else 1
    finally:
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
