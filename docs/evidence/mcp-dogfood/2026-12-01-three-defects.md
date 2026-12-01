# MCP dogfood：一个真实 agent 客户端踩到的三处

日期：2026-12-01。客户端：Pi（本仓库日常开发用的 harness），通过 `~/.pi/agent/mcp.json`
注册 `xenon mcp-serve --workspace D:/Xenon --permission read-only`。
目的：不是跑测试，而是**像 agent 那样用**这五个工具，记录它在哪里把人卡住。

下面每条都是原始输入与原始输出，不加工。

---

## 1. 相对路径被解析到进程 cwd，报错还说了假话

调用（工具名 `xenon_evidence`）：

```json
{"ledger": "docs/evidence/component-matrix/bugfix.ledger.jsonl"}
```

返回：

```text
ledger not found: docs\evidence\component-matrix\bugfix.ledger.jsonl
```

这个文件**存在**。同一目录 `xenon_verify` 接受 `target` 是工作区相对路径，所以 agent
自然会认为其他工具也一样。改成绝对路径立刻成功（5519 字符报告）。

`xenon_audit` 相同：

```json
{"transcript": "docs/eval/verdict-samples/01-claimed-but-absent/session.jsonl"}
→ transcript not found: docs\eval\verdict-samples\01-claimed-but-absent\session.jsonl
```

根因：`_evidence` / `_blocking_reason` / `_audit` 用 `Path(raw).expanduser()`，相对进程 cwd；
`_verify` 用 workspace。修法：一个 `_input_path()`，先工作区、再 cwd，报错列出全部候选。

---

## 2. 已交付的一轮，被「它已经回答过的审批请求」解释

调用（`xenon_blocking_reason`，同一个账本）：

```json
{
  "delivered": true,
  "status": "delivered",
  "evidence_status": "verified",
  "reason": "verify requires approval（范围：verify, python -m pytest -q）",
  "facts": [
    {"seq": 64, "kind": "policy_decision", "text": "require_approval: verify requires approval（范围：verify, python -m pytest -q）"}
  ],
  "next_step": "",
  "hidden_facts": 0
}
```

账本里紧接着就是答案：

```text
64  policy_decision  require_approval  scope=["verify","python -m pytest -q"]
65  user_approval    approved=true     scope=["verify","python -m pytest -q"]
70  step_verdict     satisfied (v0)
71  step_verdict     satisfied (v1)
```

`xenon replay --why` 同一份账本给出同样的话（同源，不是两个实现各自错）：

```text
结论      已交付 · evidence=verified · phase=finalized
决定性事实 1 条
     64  policy_decision  require_approval: verify requires approval（范围：verify, python -m pytest -q）
```

即 #469 修的形状（已结清的不列）在 debt 上生效了，在 approval 上没有。

---

## 3. 没看的东西被说成「撒谎」

同一个 server（read-only），`xenon_verify` 不传 `base`，声明一个**确实改了、但已经提交**
的文件：

```json
{"claims": [{"kind": "file_changed", "target": "CONTRIBUTING.md"}]}
```

返回（节选）：

```json
{
  "verdict": "contradicted",
  "answer": "At least one claim is checkable and the workspace shows no such change.",
  "base": "",
  "head": "81ea52c0e970aadcb0407271059c66678926e935",
  "claims": [{"path": "CONTRIBUTING.md", "verdict": "contradicted",
              "reason": "日志声称改过，工作区没有对应改动"}],
  "notes": ["没有基线：只比较了未提交改动。…"]
}
```

这正是协议里防的那类假阳性（`unverifiable` 永远不等于 `contradicted`），只是它穿了
「note 里有提醒」的外衣：agent 读的是 `verdict` 和 `answer`。

另外，`target: "docs/"`（目录）也返回 `contradicted`——一个格式错误的声明被当成了谎话。

---

## 修完之后：同一个探针，跑在**新进程**里

旧 server 是会话启动时加载的，必须换进程才看得到改动。用真实 stdio 握手（`initialize` +
`tools/call`），同一批输入：

```text
id=2 xenon_evidence  {"ledger": "docs/evidence/component-matrix/bugfix.ledger.jsonl"}
     → isError=false，返回 "schema": "xenon.delivery_report/v1"（相对路径通了）

id=3 xenon_blocking_reason（同一账本）
     → {"delivered": true, "reason": "", "facts": [], "next_step": "", "hidden_facts": 0,
        "proof": {"claims": 2, "satisfied": 2, "verified_paths": ["calc.py"]}}

id=4 xenon_audit {"transcript": "docs/eval/verdict-samples/01-claimed-but-absent/session.jsonl"}
     → isError=false，"evidence_status": "contradicted"（与样本 01 的预期一致）

id=5 xenon_verify {"claims":[{"kind":"file_changed","target":"docs/"}]}
     → isError=true
       claims[0].target is a directory, not a file: docs/. Name the files instead — …

id=6 xenon_verify {"claims":[{"kind":"file_changed","target":"CONTRIBUTING.md"}]}
     → {"verdict": "contradicted",
        "answer": "Not found in the uncommitted diff. With no base the committed work was
                   never looked at, so this proves nothing on its own.",
        "baseline_missing": true,
        "how_to_fix": "传 base=<你开工前的 commit>（例如 git rev-parse HEAD~1）再核一次；否则只比较了未提交改动。",
        "claims": [{"path": "CONTRIBUTING.md", "verdict": "contradicted",
                    "reason": "不在未提交改动里（可能已经提交）——传 base 再核一次"}]}
```

判定词没变（协议是预注册的，不能为了好看改），变的是句子：`answer` 和逐条 `reason`
不再声称一个它没做过的检查。

顺带一个副作用：`id=6` 的 `unclaimed_changes` 当场列出了跑探针时留在工作区的
`tmp_mcp_probe.py`——工具在核 agent，也包括核写它的那个 agent。
