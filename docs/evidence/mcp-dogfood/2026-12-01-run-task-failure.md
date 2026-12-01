# MCP dogfood 第二轮：`xenon_run_task` 崩了之后，agent 手里剩下什么

日期：2026-12-01（接 `2026-12-01-three-defects.md`）。同一台机器、同一个客户端（Pi）。

这一轮想打的是唯一会真跑内核、真写账本、真受 `--permission read-only` 约束的工具。
但配置里的 provider 当时**余额不足**（`402 Payment Required`），于是这一轮实际测到的是
更有价值的那一面：**运行在模型调用里死掉时，调用方能拿到什么。**

---

## 修之前：一句 provider 原文，什么都没有

调用：

```json
{"objective": "只回复两个字：可以", "max_steps": 2}
```

返回（原文，`isError: true`）：

```text
HTTPStatusError: Client error '402 Payment Required' for url 'https://heyroute.ai/v1/messages'
For more information check: https://developer.mozilla.org/en-US/docs/Web/HTTP/Status/402
```

对调用方（另一个 agent）来说，这句话不包含任何可执行信息：

- 是哪一次运行？没有 task id。
- 有没有留下记录？有，但它没说——`C:\Users\Administrator\.xenon\ledger\task-d86235546853.jsonl`
  当时已经写好 8 条事件了。
- 是我的任务错了，还是服务端的模型账号欠费？分不出来。
- 要不要重试？不知道。

而账本这一侧同时也有个洞：那一轮的最后一条事件是

```text
8  state_transition {"from": "thinking", "to": "failed", "reason": "strategy error"}
```

`reason` 只有 `strategy error` 六个字，**异常原文没有进账本**。也就是说「账本是真相」
这句在这一轮是不成立的：最该被记住的那条事实最先把丢了。

---

## 修之后：同一个探针，新进程，跑两遍

第一遍 `xenon_run_task`（同一句 objective）：

```json
{
  "task_id": "mcp-46330bb4",
  "phase": "failed",
  "accepted": false,
  "evidence": "unverified",
  "error": {
    "kind": "llm",
    "code": "HTTPStatusError",
    "message": "Client error '402 Payment Required' for url 'https://heyroute.ai/v1/messages' …",
    "retryable": false,
    "cause": "httpx"
  },
  "ledger": "C:\\Users\\Administrator\\.xenon\\ledger\\mcp-46330bb4.jsonl",
  "next_step": "模型调用失败（provider / 账号侧），不是任务本身失败。检查该 provider 的额度与凭据；账本已记下原因，用 `xenon_evidence` 可复读。 不可重试：重试只会得到同一个答案。"
}
```

第二遍 `xenon_blocking_reason`，读**同一份账本**：

```json
{
  "events": 8,
  "delivered": false,
  "status": "not delivered",
  "final_phase": "failed",
  "reason": "strategy error (llm): Client error '402 Payment Required' for url 'https://heyroute.ai/v1/messages' …",
  "facts": [
    {
      "seq": 8,
      "kind": "state_transition",
      "text": "运行失败：strategy error (llm): Client error '402 Payment Required' …",
      "weight": 5,
      "advice_input": {"run_failure": {"kind": "llm", "code": "HTTPStatusError", "retryable": false}}
    }
  ],
  "next_step": "模型调用失败（provider / 账号侧），不是任务本身失败。检查该 provider 的额度与凭据；账本已记下原因，用 `xenon_evidence` 可复读。 不可重试：重试只会得到同一个答案。",
  "hidden_facts": 0
}
```

两句话**逐字一致**，因为它们不是两处写出来的：`kernel/failure_advice.advice_for_run_failure()`
一份实现，`xenon_run_task` 的崩溃分支和 `replay.why()` 的 `next_step` 都读它。

---

## 这一轮改了什么

1. `utils/errors.envelope()` 按 HTTP 状态分类：`402/401/400` → `kind=llm, retryable=false`，
   `408/429/5xx` → `retryable=true`。之前 `HTTPStatusError` 落到 `internal`，调用方没法判断
   「重试」还是「去改账号」。
2. `kernel/runtime.py` 的 strategy 崩溃分支把原因写进账本：
   `strategy error (llm): <redacted message>`，并把结构化信封放进事件的 `failure` 字段
   （`_transition(..., extra=...)`）——机器可读的事实留在字段里，不靠回头解析句子。
3. `replay.why()` 把 `failed` / `aborted` 的终止转移当成**决定性事实**（在此之前
   `reason` 说对了、`facts` 却是「无」，`next_step` 是空串）。
4. `mcp/server._run_task` 自己先定 `task_id`（`mcp-xxxxxxxx`），所以**运行死掉也能报出账本路径**；
   崩溃返回结构化 payload 而不是 provider 原文。
5. `harness/runner.ledger_path_for()`：账本路径只有一处实现，报错里指的文件就是 runner 会写的那个。

## 仍然是空的

`xenon_run_task` 在 read-only 服务上跑**真正需要写**的任务会怎样，这一轮没测出来——
模型根本没起来。这是下一轮的前提条件，不是遗漏。
