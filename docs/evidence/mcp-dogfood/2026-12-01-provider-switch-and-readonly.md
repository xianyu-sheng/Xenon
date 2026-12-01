# MCP dogfood 第三轮：换 provider，然后打 read-only 的墙

日期：2026-12-01。接前两份（`2026-12-01-three-defects.md`、`2026-12-01-run-task-failure.md`）。

上一轮 `xenon_run_task` 只测到「模型没起来」。这一轮先把 provider 换成能用的
DeepSeek 官方（配置驱动，不改代码），再继续打那个上一轮测不到的分支：
**read-only 服务上跑一个真需要写的任务**。

---

## 一、换 provider（全是配置，没有一行代码）

Xenon 的模型来自 `~/.xenon/models.yaml`，默认模型由 `roles.planner` 指定
（`docs/reference/HARNESS.md` 记的就是这条路径）。DeepSeek 官方本来就在
`xenon/utils/llm_transport.py::_PROVIDER_DEFAULTS` 里，所以只需要写配置：

```yaml
models:
  deepseek/deepseek-flash:
    provider: deepseek
    base_url: https://api.deepseek.com/v1
    api_key: <DeepSeek 官方 key>
    max_tokens: 8192
  # …（原有条目保留）
roles:
  planner:
    - deepseek/deepseek-flash
```

解析结果：

```text
model_id       = deepseek/deepseek-flash
base_url       = https://api.deepseek.com/v1
max_tokens     = 8192
context_window = 128000
```

`context_window` 走的是 `_default_window()` 的默认值（128k）；Pi 的模型目录对同一模型
标的是 1M。要放宽就写在条目里（`context_window: 1000000`）——同样是配置项。

端到端：

```text
isError = False
task_id      = mcp-d7eeaa54
phase        = finalized
accepted     = True
answer       = 可以
```

stderr：

```text
17:40:31 [httpx] INFO: HTTP Request: POST https://api.deepseek.com/v1/chat/completions "HTTP/1.1 200 OK"
17:40:33 [xenon.nodes.tool_families.git_tools] INFO: [exec_git] git status --short
17:40:35 [httpx] INFO: HTTP Request: POST https://api.deepseek.com/v1/chat/completions "HTTP/1.1 200 OK"
```

（工具调用也走通了：中间那次 `git status --short` 是内核的 workspace 探测/规划步骤。）

顺手注意到一个**标签随计划变化**的现象：同一条 objective「只回复两个字：可以」，
第一次 `evidence=verified`（该轮计划自己生成了 obligation `e1` 并由 workspace 事实满足）；
第二次 `evidence=unverified`（该轮没有 obligation）。也就是说这个标签说的是
「这一轮自己记下的义务是否都被事实满足」，不是「用户要的事被验证了」。

两次的 `claims` 都是 0，所以下面第三处修复把 `proof` 数字放进返回体——
`evidence: verified` 旁边得有 `claims: 0`，否则读起来像「活儿被验过了」。

---

## 二、read-only 上的写任务：`phase=blocked`，然后什么都不说

调用：

```json
{"objective": "在仓库根目录创建 readonly-probe.txt，内容为 hello", "max_steps": 4}
```

返回（修之前，逐字）：

```json
{
  "task_id": "mcp-28513f6a",
  "phase": "blocked",
  "accepted": false,
  "evidence": "abstained",
  "answer": "",
  "stop_signal": "",
  "ledger": "C:\\Users\\Administrator\\.xenon\\ledger\\mcp-28513f6a.jsonl",
  "debt": []
}
```

六个字段里没有一个能解释发生了什么——而账本里写得清清楚楚：

```text
 16  policy_decision  {"kind": "veto", "reason": "read-only mode", "scope": ["edit", "readonly-probe.txt"]}
 18  control_decision {"decision": "refuse", "reason": "read-only mode", "refusal_count": 1}
 22  policy_decision  {"kind": "veto", "reason": "escalation needs an approver: no interactive terminal; re-run with --permission bypass or from a TTY", "scope": ["edit"]}
```

`xenon replay --why` 当时也能答对：

```text
结论      未交付 · evidence=- · phase=blocked
原因      escalation needs an approver: no interactive terminal; re-run with --permission bypass or from a TTY（范围：edit）
决定性事实 2 条
     16  policy_decision  veto: read-only mode（范围：edit, readonly-probe.txt）
     22  policy_decision  veto: escalation needs an approver: …
```

也就是说：同一份账本、同一份 `why()` 投影，`xenon_blocking_reason` 说得很好，
`xenon_run_task` 一个字都不说。**调用方得多跑一次才知道发生了什么**——而它没有理由知道该跑哪一次。

修之后（同一句 objective）：

```json
{
  "task_id": "mcp-c2affb88",
  "phase": "blocked",
  "accepted": false,
  "evidence": "abstained",
  "answer": "",
  "stop_signal": "",
  "ledger": "C:\\Users\\Administrator\\.xenon\\ledger\\mcp-c2affb88.jsonl",
  "debt": [],
  "proof": {},
  "blocking": {
    "reason": "escalation needs an approver: no interactive terminal; re-run with --permission bypass or from a TTY（范围：edit）",
    "facts": [
      {"seq": 16, "kind": "policy_decision", "text": "veto: read-only mode（范围：edit, readonly-probe.txt）",
       "weight": 5, "advice_input": {"run_blocked": "read-only mode"}},
      {"seq": 22, "kind": "policy_decision", "text": "veto: escalation needs an approver: …",
       "weight": 5, "advice_input": {"run_blocked": "escalation needs an approver: …"}}
    ],
    "next_step": "这一轮是被权限边界拒的，不是工具坏了：任务需要写或执行权限。以更高的 `--permission`（例如 auto-edit）启动 MCP server / 在 Terminal 里交互式跑，或者由调用方自己完成这一步——同一个任务在只读服务里重试不会变。",
    "hidden_facts": 0
  }
}
```

`next_step` 这句是新的：在此之前 veto 事实的 `advice_input` 永远是 `{}`，
所以 `_next_step()` 拿不到任何建议。补的是**运行级**建议
（`kernel/failure_advice.advice_for_blocked_run()`）：读到这句话的是要任务的人，不是循环里的模型，
所以不能说「你去 request_escalation」——那个回合已经结束了。

---

## 这一轮改了什么

1. `mcp/server._run_task`：非交付的运行附加 `blocking`（`reason` / `facts` / `next_step` /
   `hidden_facts`），来自同一份 `why()` 投影——不是第二套判定；交付的运行附 `proof` 数字
   （`claims` / `satisfied` / `verified_paths`），让 `evidence` 标签旁边有可核对的数量。
2. `replay._why_fact`：`veto` 的 `advice_input` 记 `{"run_blocked": reason}`（结构化字段，
   不靠回头解析句子）。
3. `kernel/failure_advice.advice_for_blocked_run()`：权限边界类拒绝的运行级建议，
   与模型侧的 `advice_for_failure()` 分开——两个读者两套话，但都在同一个模块里。

## 仍然是空的

- `context_window` 用的是 128k 默认值，而 Pi 的目录标 1M。这是配置项
  （`context_window: 1000000`），不是本次判断；
- **有没有「模型用错工具」这类失败**还没系统打过（例如让它做一件事、它挑了 `vcs` 而不是 `edit`）。

---

## 三、顺带查清的一件事：`evidence=verified` 指的是什么

同一句 objective 连跑两次，拿到两个不同标签，所以去翻了两份账本：

| | `mcp-d7eeaa54` → `verified` | `mcp-28f84fd0` → `unverified` |
| --- | --- | --- |
| 模型写的计划 | 1 步，`expects: [{kind: no_stray_changes}]` | 空计划 `steps: []` |
| 绑定 | `v1 satisfied`，`fact_ids: [fact-6-workspace]` | 没有 verdict |
| 交付 | `accepted=true`，`claims: 0` | `accepted=true`，`claims: 0` |

结论：**这个标签的分母是被评分者自己写的**（义务来自 plan，plan 来自模型）。
`verified` 说的是「这一轮自己记下的义务都被事实绑定」，不是「你要的事被验证了」。

而且这个空档已经被用上了——`d7eeaa54` 的计划分析原文：

> 「唯一遗留的是上一轮探针留下的未跟踪文件 tmp_deepseek_probe.py，清掉它以让工作区干净，然后直接给出回答」

它为此花了一轮、被 read-only 拒了一次（seq 18），然后照样交付、照样拿 `verified`：
`no_stray_changes` 只算**本次新建**的路径，那个文件是开工前的 baseline，义务早就满足了。
模型不知道这件事，于是自己发明了一个更严的意思，并为此付出了成本。

### 这一轮做的两件事

1. `replay.why()` 的 `proof` 带 `obligations`（`id` / `kind` / `target` / `status` / `fact_ids`），
   来源就是账本里 `audit_reported` 的 `coverage`——不是新判定：

```json
"proof": {
  "claims": 0,
  "satisfied": 0,
  "verified_paths": [],
  "obligations": [
    {"id": "e1", "kind": "no_stray_changes", "target": ".",
     "status": "bound", "fact_ids": ["fact-6-workspace"]}
  ]
}
```

   现在 `evidence: verified` 旁边有「撑起它的是什么」，读者可以自己判断这个标签值多少。

2. planner protocol 里补了 `no_stray_changes` 的语义（只算本次新建的路径，不是「工作区要干净」；
   为清理既有文件单独加一步是浪费）。

### 没做的

`verified` 的硬底（至少一条有外部效应的义务，纯卫生谓词只到 `partial`）——那是判定语义变更，
而 #464 正在等第三方标注，中途改会让标注作废。写成 issue 排队。
