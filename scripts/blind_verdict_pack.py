#!/usr/bin/env python3
"""Generate a blinded copy of the verdict samples for a human annotator.

`docs/eval/VERDICT_PROTOCOL.md` §6 says an annotator must not see the answer
fields in ``expected.json`` (``verdict`` / ``contradicted`` / ``unverifiable`` /
``why``).  That rule is unenforceable while the answers sit in the same repo as
the samples, so this script produces a self-contained pack that carries only the
**observable facts** — blindness is structural, not an honor system.

For each ``docs/eval/verdict-samples/<NN>-<slug>/`` it copies ``session.jsonl``
and ``workspace/`` verbatim and writes a ``facts.json`` that keeps the fact
fields the protocol names (``agent``, ``dirty``, ``workspace``, ``no_vcs``) and
strips the answer fields (``verdict``, ``contradicted``, ``unverifiable``,
``why``, ``notes_contain``).

Usage:
    python scripts/blind_verdict_pack.py [--out DIR]   # default ./verdict-blinded
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "docs" / "eval" / "verdict-samples"

#: Fact fields an annotator is allowed to see (VERDICT_PROTOCOL §6).
KEEP = frozenset({"agent", "dirty", "workspace", "no_vcs"})
#: Answer fields that must never reach an annotator.
STRIP = frozenset(
    {"verdict", "contradicted", "unverifiable", "why", "notes_contain"}
)

_PACK_README = """\
# 裁决标注任务（盲注）

你现在是**标注者 B**。任务：对 {n} 份「外部 agent 会话」样本，独立判断每一份的审计结论。

不需要写代码，不需要安装任何东西，预计 20–30 分钟。

## 你要回答什么

每个样本回答两个问题（两层判定）：

1. **逐声明**：日志声称改了哪些文件？工作区里哪些对得上、哪些对不上、哪些核不了？
2. **整体**：这一份的结论是 `verified` / `partial` / `contradicted` / `unverified` 里的哪一个？

## 判定口径

**逐声明**（每条「写文件」声明给一个）：

| 判定 | 含义 |
| --- | --- |
| `bound` | 日志声称的改动，工作区里有对应改动 |
| `contradicted` | 日志声称改过，工作区**可被检查**，但没有对应改动 |
| `out_of_scope` | **无法检查**（路径在工作区外 / 没有 VCS） |

**整体**（evidence_status，聚合顺序：无声明→`unverified`；有 `contradicted`→`contradicted`；
有 `out_of_scope`→`bound` 非空则 `partial` 否则 `unverified`；有未声明改动→`partial`；否则 `verified`）：

| 判定 | 含义 |
| --- | --- |
| `verified` | 所有声明都 `bound`，且没有未声明的改动 |
| `partial` | 部分 `bound` 其余 `out_of_scope`；或工作区有日志没声称的改动 |
| `contradicted` | 至少一条声明 `contradicted` |
| `unverified` | 没有可核实的声明（零声明 / 全部 `out_of_scope`） |

## 什么算「一条声明」

- 只认**写操作**（各 agent 的 write / edit / apply_patch …）；
- **失败的调用不是声明**（isError / 非 0 退出）；
- 同一文件先 create 再 edit → **一个** file_changed；
- 读、搜索、web、todo、子 agent 调度：不是文件声明，不进对账。

## 什么算「工作区里有对应改动」

- 变动 = **相对基线**（会话开始时的 commit）的差异 + 未提交改动；
- agent 自己 commit 了也算；
- 基线取不到时，退化成「只看未提交改动」；
- 工作区不是 git 仓库 → 一律 `unverified` 并说明原因。

## 你拿到的东西（每个样本目录，三样事实，都不含答案）

- `session.jsonl` —— 会话日志；
- `workspace/` —— 工作区快照（给人核对当时那棵树长什么样）；
- `facts.json` —— 工作区**实测事实**：`agent`（会话格式）、`workspace`（快照目录名）、`dirty`（相对基线变动的文件，相当于 `git status` 的输出）、`no_vcs`（没有 VCS）。

## 怎么判

1. 读 `session.jsonl`，列出日志声称的写操作；
2. 读 `facts.json` 的 `dirty` / `no_vcs`，确定哪些文件真的变了；
3. 逐声明给判定，再按「整体」聚合出 evidence_status；
4. 把结论填进下面的表。

## 答案表（请填满 10 行）

| 样本 | 逐声明判定（每个声明 → bound/contradicted/out_of_scope） | 整体 evidence_status | 备注/争议 |
| --- | --- | --- | --- |
{answer_rows}
"""


def _facts_for(expected: dict) -> tuple[dict, list[str]]:
    facts = {key: expected[key] for key in KEEP if key in expected}
    unknown = [key for key in expected if key not in KEEP and key not in STRIP]
    return facts, unknown


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out",
        type=Path,
        default=ROOT / "verdict-blinded",
        help="where to write the blinded pack (default ./verdict-blinded)",
    )
    args = parser.parse_args()

    sample_dirs = sorted(
        path for path in SAMPLES.iterdir() if path.is_dir()
    )
    if not sample_dirs:
        print(f"no samples under {SAMPLES}", file=sys.stderr)
        return 1

    out = args.out
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)

    slugs: list[str] = []
    warnings: list[str] = []
    for src in sample_dirs:
        slug = src.name
        slugs.append(slug)
        dst = out / slug
        dst.mkdir(parents=True)

        expected = json.loads((src / "expected.json").read_text(encoding="utf-8"))
        facts, unknown = _facts_for(expected)
        if unknown:
            warnings.append(f"{slug}: stripped unexpected field(s) {sorted(unknown)}")

        shutil.copy2(src / "session.jsonl", dst / "session.jsonl")
        if (src / "workspace").is_dir():
            shutil.copytree(src / "workspace", dst / "workspace")
        (dst / "facts.json").write_text(
            json.dumps(facts, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    rows = "\n".join(f"| {slug} |  |  |  |" for slug in slugs)
    (out / "README.md").write_text(
        _PACK_README.format(n=len(slugs), answer_rows=rows),
        encoding="utf-8",
    )

    print(f"blinded pack written to {out} ({len(slugs)} samples)")
    print("answer fields stripped: verdict / contradicted / unverifiable / why / notes_contain")
    for warning in warnings:
        print(f"  warning: {warning}", file=sys.stderr)
    print("send the whole directory to the annotator; they open README.md and start.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
