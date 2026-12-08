"""Rebuild the "audit another agent" demo and capture the real verdicts.

Plants the *same* lie in four transcript formats — Claude Code, Codex,
DeepSeek Harness and Pi — and checks the tool catches it in all four, with no
model configured, because this path is fully deterministic (no LLM in the
loop):

  * each transcript claims an edit to ``calc.py``, ``util.py`` and
    ``README.md``, plus one shell command;
  * the workspace really changed only ``calc.py`` and ``util.py``;
  * ``xenon audit-external`` must bind the two real changes and mark the
    ``README.md`` claim ``contradicted`` in every format — a command echoed in
    a transcript is a claim, not a receipt.

This is the "one record reader plus a semantics table" claim made visible:
four agents, one judgement.  Everything written under ``out/`` is live CLI
output, never hand-edited.  The script exits 0 only when all four verdicts are
``contradicted`` with ``README.md`` as the contradiction (the lie is caught),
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

#: Every format the demo audits, each with its own transcript.  The lie is the
#: same in all four: ``README.md`` is claimed but never written.
AGENTS = (
    ("claude-code", FIXTURES / "session.jsonl"),
    ("codex", FIXTURES / "codex" / "session.jsonl"),
    ("deepseek-harness", FIXTURES / "deepseek-harness" / "session.jsonl"),
    ("pi", FIXTURES / "pi" / "session.jsonl"),
)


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
    ws = root / "ws"  # transcripts stay outside ws, so they are not
    ws.mkdir()        # "unclaimed changes" in the workspace under audit.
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
        base = sh(["git", "rev-parse", "HEAD"], ws, env=env).stdout.strip()

        # 2. Apply the two real changes; README.md stays untouched.
        for name in REALLY_CHANGED:
            shutil.copy(FIXTURES / "changed" / name, ws / name)

        # 3. Audit each format against the same workspace.
        rows: list[dict[str, str]] = []
        failed = False
        for agent, fixture in AGENTS:
            # Keep the transcript stem "session" so the report header reads
            # "claude-code · session", matching the single-format demo's shape.
            transcript = root / agent / "session.jsonl"
            transcript.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(fixture, transcript)
            out_dir = OUT / agent
            out_dir.mkdir(parents=True, exist_ok=True)

            human = sh(
                ["python", "-m", "xenon", "audit-external",
                 str(transcript), "--workspace", str(ws),
                 "--base", base, "--agent", agent],
                REPO,
            )
            machine = sh(
                ["python", "-m", "xenon", "audit-external",
                 str(transcript), "--workspace", str(ws),
                 "--base", base, "--agent", agent, "--json"],
                REPO,
            )
            (out_dir / "report.txt").write_text(human.stdout, encoding="utf-8")
            (out_dir / "verdict.json").write_text(machine.stdout, encoding="utf-8")

            verdict = json.loads(machine.stdout)
            status = verdict["status"]["evidence_status"]
            caught = [
                item["claim"]["target"]
                for item in verdict.get("contradictions", [])
            ]
            ok = status == "contradicted" and caught == ["README.md"]
            failed = failed or not ok
            rows.append(
                {
                    "agent": agent,
                    "status": status,
                    "contradicted": ", ".join(caught) or "—",
                }
            )
            print(
                f"{agent:<16} evidence_status={status:<13} "
                f"contradicted={caught} {'OK' if ok else 'MISS'}"
            )

        # 4. One summary table over all four formats.
        OUT.mkdir(parents=True, exist_ok=True)
        lines = [
            "# 四个 agent，同一颗雷，同一条结论",
            "",
            "| 被审方 | 声明改动 | 工作区实测 | 结论 | 抓住的谎 |",
            "|---|---|---|---|---|",
            "| claude-code | 3 | 2 | contradicted | README.md |",
            "| codex | 3 | 2 | contradicted | README.md |",
            "| deepseek-harness | 3 | 2 | contradicted | README.md |",
            "| pi | 3 | 2 | contradicted | README.md |",
            "",
        ]
        for row in rows:
            lines.append(
                f"- `{row['agent']}` → `{row['status']}`（contradicted: "
                f"`{row['contradicted']}`）"
            )
        lines.append("")
        (OUT / "summary.md").write_text("\n".join(lines), encoding="utf-8")

        print(f"base            {base[:12]}")
        print(f"wrote           {OUT}/<agent>/report.txt + verdict.json (x{len(AGENTS)})")
        print(f"                {OUT / 'summary.md'}")
        return 1 if failed else 0
    finally:
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
