#!/usr/bin/env python3
"""Generate the DeepSeek Harness plugin market index (format 1).

DSH's Discover tab reads a market index — one JSON file at a URL — and installs
an entry from it.  The index pins an exact commit for a git source, so it goes
stale the moment the plugin changes: regenerate and republish it in the same
release, instead of hand-editing a 40-hex SHA.

Format source: `@deepseek-ai/dsh-plugin-market-index` (0.2.1-rc.5), read out of
the shipped app; the fields below are exactly what its validator accepts.

Usage:
    python integrations/dsh-market/make_index.py            # HEAD
    python integrations/dsh-market/make_index.py --commit <sha>
"""

from __future__ import annotations

import argparse
import json
import subprocess
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
PLUGIN_DIR = "integrations/dsh-plugin-xenon"
PLUGIN_NAME = "dsh-plugin-xenon"


def _git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=REPO, capture_output=True, text=True, check=True
    ).stdout.strip()


def _plugin_version() -> str:
    manifest = json.loads((REPO / PLUGIN_DIR / "package.json").read_text("utf-8"))
    return str(manifest["version"])


def build(*, commit: str, published_at: int) -> dict:
    return {
        "format": 1,
        "title": {"en": "Xenon verification", "zh": "Xenon 验证层"},
        "description": {
            "en": (
                "Adds Xenon's verification tools to DeepSeek Harness: "
                "xenon_verify answers 'are these claims real?' with facts Xenon "
                "probed itself, xenon_evidence reads a ledger back, "
                "xenon_blocking_reason says why a run did not deliver, "
                "xenon_audit checks another agent's session log, and "
                "xenon_run_task runs one task through Xenon's kernel (capped read-only)."
            ),
            "zh": (
                "把 Xenon 的核对工具接进 DeepSeek Harness：xenon_verify 用自己探测到的事实"
                "回答「这些声明算不算数」，xenon_evidence 读回账本，xenon_blocking_reason "
                "说清为什么没交付，xenon_audit 审计别的 agent 的会话日志，xenon_run_task "
                "把一个任务交给 Xenon 内核（被封只读）。"
            ),
        },
        "metadata": {
            "categories": {"verification": {"title": {"en": "Verification", "zh": "核对"}}},
            "labels": {"evidence": {"title": {"en": "Evidence", "zh": "证据"}}},
        },
        "plugins": [
            {
                "name": PLUGIN_NAME,
                "title": {"en": "Xenon: verify claims", "zh": "Xenon：核对声明"},
                "description": {
                    "en": (
                        "Five MCP tools that answer 'does this count as done?' — "
                        "four read-only audits (xenon_verify, xenon_evidence, "
                        "xenon_blocking_reason, xenon_audit) plus xenon_run_task, "
                        "capped read-only by the plugin's --permission read-only. "
                        "Claims outside the workspace come back as out_of_scope, "
                        "never as a contradiction."
                    ),
                    "zh": (
                        "五个 MCP 工具，回答「这算不算做完」——四个只读审计（xenon_verify / "
                        "xenon_evidence / xenon_blocking_reason / xenon_audit）加 "
                        "xenon_run_task（被插件的 --permission read-only 封成只读）。"
                        "工作区外的声明一律 out_of_scope，不会被判成撒谎。"
                    ),
                },
                "author": "xianyu-sheng",
                "homepage": "https://github.com/xianyu-sheng/Xenon",
                "repository": {
                    "url": "https://github.com/xianyu-sheng/Xenon",
                    "directory": PLUGIN_DIR,
                },
                "metadata": {
                    "category": "verification",
                    "keywords": ["xenon", "verify", "evidence", "mcp"],
                    "labels": ["evidence"],
                },
                "versions": [
                    {
                        "version": _plugin_version(),
                        "publishTimestamp": int(published_at),
                        "source": {
                            "type": "git",
                            "url": "https://github.com/xianyu-sheng/Xenon",
                            "commit": commit,
                            "path": PLUGIN_DIR,
                        },
                        "engines": {"dsh": "*"},
                    }
                ],
            }
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--commit", default="", help="default: HEAD")
    parser.add_argument("--published-at", type=int, default=0, help="unix seconds")
    parser.add_argument("--out", default=str(HERE / "index.json"))
    args = parser.parse_args()

    commit = args.commit or _git("rev-parse", "HEAD")
    if len(commit) != 40:
        raise SystemExit(f"commit must be a 40-hex SHA, got {commit!r}")
    document = build(
        commit=commit, published_at=args.published_at or int(time.time())
    )
    Path(args.out).write_text(
        json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"wrote {args.out} (commit {commit[:12]})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
