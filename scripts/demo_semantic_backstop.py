"""Re-runnable demo: the compaction semantic backstop (XENON.plan.md §八 ②).

Shows, with the *real* view pipeline and a real ledger, that folding history
does not erase the current invariants the model still has to act on:

  * write-scope   — what paths it may write (security-critical),
  * plan-goal     — the goal it is still pursuing,
  * worktree-vs-baseline — the baseline the finalizer diffs against.

No model, no API key, no network: everything here is a pure function of the
ledger.  Run it against your installed copy to confirm the fix is live:

    python scripts/demo_semantic_backstop.py
"""

from __future__ import annotations

import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from xenon.kernel.contracts import Budget, TaskMode
from xenon.kernel.decision_chain import semantic_backstop
from xenon.kernel.view.base import _summary, _working_set
from xenon.ledger.events import EventKind, EventSource
from xenon.ledger.store import Ledger

for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8")
    except AttributeError:
        pass

RULER = "─" * 72


def main() -> int:
    with TemporaryDirectory() as d:
        led = Ledger.open(Path(d) / "demo.jsonl", task_id="demo-backstop")

        # The three invariant carriers (oldest, so they are the first to fold).
        led.append(
            EventKind.INTAKE_RECORDED,
            EventSource.RUNTIME,
            {
                "mode": "task",
                "constraints": ["不要修改 src/calc.py"],
                "write_scope": {
                    "allows_write": True,
                    "allowed_paths": ["src/a.py"],
                    "protected_paths": ["src/calc.py"],
                },
                "obligations": [
                    {"id": "o1", "kind": "file_changed", "target": "src/a.py"}
                ],
            },
        )
        led.append(
            EventKind.WORKSPACE_PROBED,
            EventSource.RUNTIME,
            {
                "head": "abc123",
                "baseline_paths": ["vendor/dep.c"],
                "dirty_paths": [],
                "verified_paths": [],
                "created_paths": [],
            },
        )
        led.append(
            EventKind.PLAN_ACCEPTED,
            EventSource.RUNTIME,
            {"plan": {"analysis": "修复 add 函数返回 a-b 的 bug", "steps": [{"id": 1}]}},
        )

        # A flood of receipts to blow the context budget and force a fold.
        for i in range(120):
            led.append(
                EventKind.TOOL_RECEIPT,
                EventSource.RUNTIME,
                {
                    "receipt": {
                        "tool": "bash",
                        "status": "ok",
                        "observation": "x" * 120,
                        "effects": [],
                        "receipt_id": f"r{i}",
                        "raw_ref": f"r{i}",
                    }
                },
            )

        events = tuple(led.read())
        working_set, compacted, folded = _working_set(
            events, mode=TaskMode.TASK, budget=Budget(max_tokens=4000)
        )

        print(RULER)
        print("1) 真实账本 → 视图折叠（确定性，零 LLM）")
        print(RULER)
        print(f"   总事件 {len(events)}，被折叠 {len(compacted)} 个")
        print(f"   折叠的事件种类: {sorted({f['kind'] for f in folded})}")

        print()
        print(RULER)
        print("2) digest 条目里活下来的语义兜底（backstop）")
        print(RULER)
        for item in working_set:
            if item.get("kind") == "elided":
                why = item.get("why") or []
                backstop = item.get("backstop") or []
                if backstop:
                    print("   backstop (当前不变量，不因折叠而丢):")
                    for line in backstop:
                        print(f"     • {line}")
                else:
                    print("   (无 backstop：不变量事件未被折叠，仍在工作集里)")
                if why:
                    print("   why (决策原因):")
                    for line in why:
                        print(f"     • {line}")
                break

        print()
        print(RULER)
        print("3) 单独看提取器：semantic_backstop 纯函数输出")
        print(RULER)
        summaries = [_summary(e) for e in events]
        # Drop the receipts too, so all three invariants are in the fold set.
        dropped = [s for s in summaries if s["kind"] != "tool_receipt"]
        for line in semantic_backstop(dropped):
            print(f"   {line}")

        print()
        print("结论：折叠把『发生过什么』压成摘要，但 write-scope / plan-goal /")
        print("      worktree-vs-baseline 三个当前不变量被确定性重注入，不丢。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
