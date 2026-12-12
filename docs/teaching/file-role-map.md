# 文件 → role 对照表

> 把「每个文件对应一个 role」固化下来——单循环内核里，一个文件承担**一个**职责；
> 一个文件可能被多处 import，但角色唯一。表里的 role 来自各模块 docstring 与
> `docs/ARCHITECTURE.md` §4（权威视图），非推测。

**覆盖范围**：运行时核心（kernel / ledger / catalog / nodes / engine / memory / mcp）
逐文件列出；harness / session / repl 只列**承重文件**，其余命令面/表现层由
`command_groups/`（自动发现）与 `render.py` 等聚合，不逐个铺开。

图例：`包名/` 表示子包（内含多个文件），`文件.py` 表示单文件。

---

## kernel/ — 单循环内核（唯一判定点）

| 文件 | role |
|---|---|
| `runtime.py` | **LoopRuntime**：唯一写者、唯一状态机；提案→否决→执行→验证→记录 |
| `phases.py` | 合法任务阶段转移（intake→running→tool_call→reconciling→auditing→delivering→finalized） |
| `contracts.py` | 类型契约：receipt / claim / obligation / verdict / spec / capability / risk（kernel 只认这些语义） |
| `controller.py` | **VerificationController**：V0/V1/V2 确定性裁决（repair / replan / abstain / abort） |
| `audit.py` | V2 审计原语：obligation 确定性绑定账本事实（0 匹配 unresolved / 多匹配 ambiguous / 无检查 abstain） |
| `finalize.py` | **FinalizeGuard**：唯一确定性硬判定（交付 / 不交付） |
| `compaction.py` | 确定性工作集折叠（非模型压缩）：钉标签事件，按字符预算折 digest |
| `tokens.py` | `count_tokens`：唯一 token 计数（tiktoken cl100k_base + CJK 启发式） |
| `loop_signals.py` | **StuckDetector**：循环/卡死检测（identical_call / repeated_failure / capability_cycle / no_progress） |
| `failure_advice.py` | 把失败回执转成模型可执行的下一步 |
| `loop_advice.py` | 把卡死信号转成模型可执行的下一步 |
| `decision_chain.py` | 确定性决策链提取（零 LLM） |
| `cancel.py` | 取消作为一等结果（`ModelCancelled`） |
| `usage.py` | 循环 token 记账 |
| `session_grants.py` | 会话授权（design §9 的「三答案」） |
| `session_history.py` | 本会话早前回合（每条一记录，来自账本自身） |
| `steering.py` | 操作员转向，作为账本事件 |
| `view_consistency.py` | 第二道闸：账本对账本自检（不对外） |
| `workspace.py` | 工作区真实样貌（在模型猜之前告诉它） |
| `lesson_proposer.py` | `LessonProposal` + `LESSON_SOURCE_EVENTS`（教训来源事件集单一来源） |
| `lessons.py` | 证据门控教训：只从 harness 判定的失败学，别的都不学 |
| `protocols.py` | 内核角色的结构协议（`host.run_turn`） |
| `policies/` | 权限模式（`PermissionPolicy`） |
| `strategies/` | 提案策略（`LoopProfile` / `Strategy.propose`） |
| `view/` | 只读投影（`ModelView` / `PlanView` / `EvidenceView`） |

## ledger/ — 证据链（唯一真相源）

| 文件 | role |
|---|---|
| `store.py` | append-only JSONL + 哈希链 + anchor；单写者 + 崩溃恢复 |
| `events.py` | 事件模型：每条带 `seq` / `prev_hash` / `content_hash`；回执 = 原子事件 |
| `tree.py` | 分支校验（`verify_tree` 连子分支一起验） |
| `projections.py` | 只读投影（带 `input_seq`，同一前缀逐字节重放） |
| `retention.py` | 可选归档 |
| `migrate.py` | 显式导入 legacy（不做启动扫描） |
| `conversation.py` | 对话回合 |
| `producer.py` | 事件生产 |

## catalog/ — 能力目录（工具名唯一真相源）

| 文件 | role |
|---|---|
| `specs.py` | `ToolSpec`：CORE / LEGACY / MCP 三组，capability / effect / risk / params_schema |
| `catalog.py` | capability→ToolSpec 绑定（唯一命中 / 歧义显式，不静默取一个） |
| `gateway.py` | `ToolGateway`：唯一副作用入口（内部包 legacy `ToolExecutor`） |
| `finalizer.py` | 交付提交（只 stage 已验证路径） |
| `worktree.py` | worktree delta（V0 校验用） |

## nodes/ — 工具执行层

| 文件 | role |
|---|---|
| `tool_executor.py` | 7 阶段管线：分类→校验→审批→执行→重试→审计 |
| `tool_results.py` | 会话级完整工具结果缓存（`ToolResultStore`，懒加载回读；从 `session/` 迁来） |
| `tool_node.py` | 路径围栏（符号链接/junction/UNC）/ 命令黑名单 / `register_tool` 模块白名单 |
| `tool_registry.py` | `BUILTIN_TOOL_REGISTRY`：风险与参数 schema 单一来源 |
| `tool_classify.py` | `classify_tool`（INFO/WRITE/SENSITIVE）+ `required_execution_level`（1/2/3）+ 执行策略拒绝文本 |
| `approval_policy.py` | 边界审批（写目标 / 授权绑定） |
| `param_validation.py` | 参数幻觉校验 |
| `path_targets.py` | 写目标路径解析 |
| `evidence_contracts.py` | 工具结果解析契约 |
| `tool_output.py` / `tool_result.py` | 工具输出 / 结果信封 |
| `tool_security.py` / `network_security.py` | 工具 / 网络安全 |
| `base.py` / `llm_node.py` / `router_node.py` | 节点基类 / LLM 节点 / 路由节点 |
| `sandbox_roots.py` | 沙箱根 |
| `tool_families/` | 12 族工具实现 |

## engine/ — 工具执行底座（历史目录名，非运行时）

| 文件 | role |
|---|---|
| `context.py` | `AgentContext`：共享状态底座（gateway / nodes / repl 共用） |
| `callbacks.py` | UI 回调（`EngineCallback` / `SilentCallback`） |
| `tool_tracker.py` | 执行观测 |
| `tool_runtime.py` | 工作区注入 |
| `tool_profiles.py` | 工具 profile（core / legacy）门控 |
| `tool_gate.py` | 黑名单 / 参数级门控（统一门控） |
| `circuit_breaker.py` | 每工具失败熔断（closed/open/half_open） |
| `scheduler.py` | `DAGScheduler`：子代理调度 |
| `task_recipe.py` | recipe 校验 |
| `task_state.py` | legacy 任务续接（`turn_flow` 仍用） |
| `evidence_gate.py` | 仅保留 `GateVerdict`（收缩后） |

> 目录名 `engine/` 冻结不改（改目录名会让 217 个历史账本路径失效），
> 见 `docs/design/legacy-retirement-plan.md` §0.4。

## memory/ — 记忆（四作用域）

| 文件 | role |
|---|---|
| `candidate.py` | 记忆候选检测 |
| `backend.py` | 存储后端 |
| `retrieval.py` | 检索（词法） |
| `compiler.py` | 编译进上下文（8% 窗口预算 + 保守 token 估算，刻意不并入 `count_tokens`） |
| `service.py` | `MemoryPolicy` / 生命周期 + `context_budget()`（窗口预算单一来源） |
| `registry.py` | 后端注册 |
| `models.py` | 类型（`MemoryRecord` / `MemoryScope` / …） |
| `locking.py` | 并发锁 |

## mcp/ — 双端 MCP

| 文件 | role |
|---|---|
| `client.py` | MCP 客户端（消费别的 server） |
| `transport.py` | stdio / SSE 传输 |
| `registry.py` | `MCPRegistry`：`tool_map` + 短名歧义（只写不读的死分类已删） |
| `server.py` | MCP server：verify / evidence / blocking_reason / audit / run_task |

## harness/ — 无头编排（承重文件）

| 文件 | role |
|---|---|
| `runner.py` | 无头驱动（真实工作区 / 真实工具层 / 真实账本） |
| `llm.py` | 提示词 / 工具调用 |
| `child.py` / `child_worker.py` | 子进程 + 分支封存 |
| `intake.py` / `plan.py` / `cli.py` | 任务接入 / 计划 / 命令行 |
| `sink.py` / `summarizer.py` | 输出汇聚 / 摘要 |
| `lessons.py` / `learning.py` | 教训（复用 kernel `lesson_proposer`，见 P0-2） |
| `request_budget.py` | 请求预算 |

## session/ — legacy L0 链（仍支撑 /resume /evidence）

`tree.py`（会话树）· `events.py`（旧哈希链）· `archive.py` · `projection.py` · `query.py`。
（`tool_results.py` 已迁 `nodes/`，非 legacy 链。）
非内核路径；迁到 `ledger/` 后退役（见 legacy-retirement-plan §3）。

## repl/ — 交互层（承重文件）

| 文件 | role |
|---|---|
| `repl.py` | 主循环 + 命令路由 |
| `runtime_adapter.py` | 内核回合适配（`should_route_to_kernel`） |
| `kernel_host.py` | 内核宿主 |
| `turn_flow.py` | legacy 回合编排（direct chat） |
| `direct_chat.py` | 直聊路径 |
| `turn_contract.py` | 回合契约（意图分类 + 正则护栏） |
| `render.py` | 渲染（含「待人工核验」披露面板） |
| `approval_ux.py` | 边界审批交互 |
| `command_groups/` | 命令组（自动发现，无需中心文件） |

## 顶层入口

| 文件 | role |
|---|---|
| `main.py` | CLI 主入口 |
| `modes.py` | 模式唯一来源（7 个模式名 / 6 个 profile） |
| `replay.py` | `replay <ledger> --why`：首屏结论 + ≤5 条决定性事实 |
| `report.py` | 报告 |
| `trace.py` | 留痕（harness 边界抄一份） |
| `external.py` / `adapters/` / `integration_cli.py` | 外部集成（判定 / 各 agent 读取器 / 稳定 CLI 契约） |
| `observability.py` | 观测层 |
