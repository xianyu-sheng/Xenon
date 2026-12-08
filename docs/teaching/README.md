# 逐子系统教学（一句话 + 一张图）

> 把 Xenon 拆成 7 个子系统，每个都能**一句话**讲清本质、**一张图**看清水流、
> **几个文件**定位实现。配合 [`file-role-map.md`](file-role-map.md) 的
> 「文件→role」对照表一起读。整体权威视图见
> [`../ARCHITECTURE.md`](../ARCHITECTURE.md) §0 与
> [`../adr/0001-single-loop-kernel.md`](../adr/0001-single-loop-kernel.md)。

7 个子系统环环相扣，但各自边界清晰：

1. **loop** —— 唯一控制流
2. **ledger** —— 唯一真相源
3. **工具** —— 唯一副作用入口
4. **压缩** —— 确定性上下文预算
5. **记忆** —— 透明长期记忆
6. **MCP** —— 双端（既消费、又作为 server）
7. **审计** —— 确定性验证与外部审计

---

## 1. loop（单循环内核）

**一句话**：整个系统只有一条控制流——模型只**提案**（propose），确定性策略**否决**（veto），
网关**执行**（execute），控制器**验证**（verify），账本**记录**（record）。

```
TaskSpec → LoopRuntime（唯一 writer，Plan→React→Reflect 三阶段）
   view     = Projection(ledger[0..seq], catalog, spec)
   action   = Strategy.propose(view)      # 模型只提案（claim-*）
   decision = Policy.check(action)        # 确定性 veto / approval
   receipt  = Gateway.execute(action)     # 唯一副作用入口
   verdict  = Controller.reconcile(...)   # V0 / V1 / V2
   event    = Runtime.append(...)         # 唯一 durable write
→ Finalizer（只 stage 已验证路径，生成交付提交）
```

**关键文件**：`kernel/runtime.py`（唯一写者）、`kernel/phases.py`（阶段机）、
`kernel/contracts.py`（类型）、`kernel/policies/` `kernel/strategies/` `kernel/view/`、
`catalog/gateway.py`（副作用入口）、`catalog/finalizer.py`（交付闸门）。

## 2. ledger（账本）

**一句话**：一个任务一个 JSONL 文件、一个写者、一条哈希链——「回执」是原子事件
而不是散文日志，任何投影都能从同一前缀**逐字节重放**。

```
LoopRuntime（唯一写者）
   └─ Ledger.append(event)  ── 每条带 seq · prev_hash · content_hash
         ├─ store.py      单写者 + 崩溃恢复 + anchor 检测截断
         ├─ events.py     事件模型（回执 = 原子事件）
         ├─ tree.py       verify_tree 分支校验
         ├─ projections.py 只读投影（带 input_seq，可回放）
         └─ retention.py / migrate.py  归档 / 显式导入 legacy
```

**关键文件**：`ledger/store.py` `events.py` `tree.py` `projections.py` `migrate.py`。

## 3. 工具（tool system）

**一句话**：kernel 只认 capability / obligation / receipt，**工具名只活在 catalog**；
所有副作用经 7 阶段 ToolExecutor，风险与审批按注册表**单一来源**判定。

```
catalog（capability → ToolSpec → ToolCall）
   ├─ specs.py      CORE / LEGACY / MCP 三组 ToolSpec
   ├─ catalog.py    capability 绑定（唯一命中 / 歧义显式）
   └─ gateway.py    唯一副作用入口
        └─ nodes/tool_executor.py   7 阶段：分类→校验→审批→执行→重试→审计
              ├─ tool_classify.py   classify_tool + required_execution_level
              ├─ tool_node.py       路径围栏 / 命令黑名单
              ├─ tool_registry.py   BUILTIN_TOOL_REGISTRY（单一来源）
              └─ tool_families/     12 族工具
```

**关键文件**：`catalog/specs.py` `catalog/catalog.py` `catalog/gateway.py`、
`nodes/tool_executor.py` `tool_node.py` `tool_registry.py` `tool_classify.py`。

## 4. 压缩（context / compaction）

**一句话**：内核**绝不用模型压缩历史**——折叠是账本的纯函数：标签事件
（债务 / 失败回执 / 判决）被钉住，其余按字符预算竞争，输掉的折成一条 digest。

```
ledger → view/base.py（形状） + compaction.py（尺寸策略）
   ├─ 标签事件 pin：debt / failed receipt / verdict
   ├─ 其余按字符预算竞争
   └─ 输掉 → 一条 ELIDED digest（“某工具在 seq N 以某状态跑过”）
```

**关键文件**：`kernel/compaction.py`、`kernel/view/`、`kernel/tokens.py`（唯一 token 计数）。
（记忆注入的 8% 窗口预算见下节；`repl/context_manager.py` 是 legacy direct chat 的历史管理。）

## 5. 记忆（memory）

**一句话**：四作用域（user / project-local / project-shared / session）的透明、
用户治理长期记忆——检测（候选）→ 存储（backend）→ 检索（retrieval）→
编译进上下文（compiler）→ 生命周期（service）。

```
candidate.py（检测候选）→ backend.py（存储）→ retrieval.py（检索）
   → compiler.py（编译进上下文，8% 窗口预算 context_budget）
   → service.py（MemoryPolicy 生命周期，context_window_fraction 单一来源）
registry.py（backend 注册）· models.py（类型）· locking.py（并发）
```

**关键文件**：`memory/candidate.py` `backend.py` `retrieval.py` `compiler.py` `service.py`。
（v1 `repl/memory.py::MemoryStore` 只读兼容，`/memory migrate` 迁到 v2。）

## 6. MCP（双端 MCP）

**一句话**：Xenon 既**消费**别的 MCP server（stdio 传输 + registry + per-tool ToolSpec 注入），
自己也**作为** MCP server 暴露证据（verify / evidence / blocking_reason / audit / run_task）。

```
消费端：mcp/client.py → mcp/registry.py（tool_map + 短名歧义）
        → catalog MCP_SPECS → 循环注入（per-tool，非全塞给模型）
服务端：mcp/server.py（JSON-RPC over stdio，fail-closed 只读起步）
   ├─ xenon_verify          “我声称改了这些，是真的吗？”
   ├─ xenon_evidence        读账本回执（claims / receipts）
   ├─ xenon_blocking_reason 为什么没交付，下一步做什么
   └─ xenon_audit           审计别的 agent 的 transcript
```

**关键文件**：`mcp/client.py` `transport.py` `registry.py` `server.py`、`catalog/specs.py`（MCP_SPECS）。

## 7. 审计（audit）

**一句话**：LLM 可以提案覆盖，但**绝不裁决**——obligation 被确定性绑定到账本事实：
零匹配 unresolved、多匹配 ambiguous、无确定性检查 abstain，报告只是数据。

```
audit.py（V2 审计原语，确定性 binder）
   obligation → ledger facts
   ├─ 0 匹配   → unresolved（阻止交付，直到有 fact 或用户接受）
   ├─ 多匹配   → ambiguous（不静默取一个）
   └─ 无检查   → abstain（不猜，交用户）
controller.py（V0 receipt 不变量 / V1 step 后置条件 / V2 coverage）
finalize.py（FinalizeGuard：唯一确定性硬判定）
外部审计：mcp/server.py 的 xenon_audit（审计别的 agent）
```

**关键文件**：`kernel/audit.py` `controller.py` `finalize.py`、`mcp/server.py`。
