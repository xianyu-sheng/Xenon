# Xenon 三标准审查与实施计划

> 生成：2026-12-06 · 工作文档（未纳入 git，是否 commit/gitignore 由你定）
> 目的：把审查发现落盘，作为「逐步实现 + 对照审查」的锚点，避免上下文压缩导致目标漂移。
>
> 核实状态图例：`✅已核实=真问题` · `⚠️待核实` · `❌已核实=非问题(刻意保留)`

## 一、总判断

对照三条标准（特色 / 思想简单 / 每部分可讲解但真正能用）：

| 标准 | 状态 | 一句话 |
|---|---|---|
| 特色（双端 MCP + 外部审计） | ✅ 已达标，真差异化 | 被 253 文件、31.5k REPL 外壳稀释 |
| 思想简单（内核/结构） | ⚠️ 内核简单了，结构没走完 | 循环重复已杀，但若干"同一概念多点实现"待核实 |
| 可讲解 + 真正能用 | ⚠️ 可讲解达标，能用未证明 | kernel 没重跑 benchmark、无长时验证（README 自认） |

一句话：**Xenon 不缺想法、不缺特色，缺的是「代码收尾」和「能用证据」。**

## 二、真实分层（已核实）

```
repl/     31.5k  交互外壳（~8 转向文件承重，其余命令面+表现层）
  └─ harness/   8k  无头驱动（runner/llm/child/learning）
      └─ kernel/  13k  单循环证据机（runtime 4526 + contracts + policies）
          └─ catalog/gateway → nodes/tool_executor → engine/*   工具执行底座
```

- 七个引擎**真的死了**（`repl.py:114-116` "no second runtime, no escape hatch to legacy engines"）。
- `engine/` 不是第二运行时，是工具执行底座被 ~40 处复用；目录名 "engine" **冻结不改**（`legacy-retirement-plan.md §0.4`：改名会让 217 个历史账本路径与文档失效），内部按语义迁移/退役（见 P0-7）。
- CLAUDE.md 关于 `engine/` = "引擎层（ReAct/PlanExecute/Reflection 等）" 的描述**已修正**为"工具执行层（历史目录名）"（P0-7）。

## 三、「同一概念多点实现」候选清单（⚠️ 逐条核实后才能动手）

| # | 概念 | 份数 | 位置（agent 报告，待核实） | 核实状态 |
|---|---|---|---|---|
| 1 | 证据 evidence | 3 | engine/evidence_gate.py / kernel/audit.py / repl/kernel_evidence.py | ❌ 非重复：evidence_gate 只留 `GateVerdict` 是刻意保留（`docs/design/legacy-retirement-plan.md:54` 标记"已完成"；`docs/evidence/mechanism-audit/residue-removal.md` 有记录）。audit.py 是 V2 真判决、kernel_evidence.py 是只读视图，三者不同层。**取消此条。** |
| 2 | 任务状态 task-state | 4 | engine/task_state.py(1220) / repl/task_state.py / ledger/projections.py / session/projection.py | ⚠️ 待核实（`legacy-retirement-plan.md:102` 说 task_state.py 刻意保留给 legacy 续接） |
| 3 | 卡死/循环检测 | 3 | kernel/loop_signals.py / engine/circuit_breaker.py / engine/scheduler.py | ❌ 非重复：三者是三个不同机制。`loop_signals.StuckDetector` 是唯一的循环/卡死检测（engine 旧 `LoopDetector` 已删，docstring 自述）；`circuit_breaker` 是每工具失败熔断（工具健康，非循环）；`scheduler` 是 DAG 工作流调度。**取消此条** |
| 4 | 工具分类/门控 | 2+ | tool_classify 双函数 / tool_gate 8 闸 vs kernel gateway | ✅ 已核实：分层非重复。`classify_tool`(风险类别) + `required_execution_level`(权限级别) 相关但语义不同（后者有 `mcp_call` 无参数→level-1 的刻意特判，测试钉住）；`ToolGate`(engine) 是统一门控（黑名单+参数校验，自述已融合三系统）；`ToolGateway`/`LegacyToolGateway`(kernel/catalog) 是协议+适配器。真问题在 #6 |
| 5 | token 估算 | 6 | kernel/tokens.py(权威) / memory/compiler.py(保守) / utils/token_estimator.py(死+错) / repl/context_manager.py(刻意) / repl/difficulty_estimator.py(错) / view/base.py+usage.py(反方向) | ✅ 已核实并处理：非"三份重复"，而是 1 权威 + 2 错误方向 `//2`（已删/已修）+ 2 刻意正确方向 + 2 反方向换算（见 P0-3） |
| 6 | 风险名单 | 2 | tool_classify.py 硬编码 vs tool_registry.py if/elif | ✅ 已核实为真并修复：硬编码 `_SENSITIVE_TOOLS`/`_WRITE_TOOLS` 是迁移兜底，注册表是唯一来源（`tool_registry.py:233` 注释）；但 `required_execution_level` 先查硬编码后查注册表（与其自身注释矛盾），致 `register_tool` 从 SENSITIVE 降为 WRITE（级别 2）。已重排为注册表优先 |
| 7 | MCP 分类 | 2 | tool_classify.py 正则 vs mcp/registry.py 关键词表 | ✅ 已核实并删除：`CATEGORY_KEYWORDS`/`infer_category` 是"仅供展示"的死数据（docstring 自承无消费者），且是封闭关键词集合分类，违反 CLAUDE.md「通用设计，而非特例枚举」；`tool_categories` 只写不读。`tool_classify.py` 的正则是**活代码**（`classify_tool`/`required_execution_level` 对 MCP 远端工具名的语义判断，有测试钉住），非重复。已删 registry 侧死数据（见 P0-8） |
| 8 | 记忆 v1/v2 并行注入 | 2 | repl.py `_inject_memories` / memory_cmd.py v1 命令面 | ❌ 非重复：v1=`repl/memory.py::MemoryStore` 刻意保留为只读兼容（docstring 明写 "read compatibility"；生产无 v1 写入口；`/memory migrate` 已存在）。退役属数据迁移生命周期，非代码收口。原「#424 排 1.3」误记——#424 是「语义教训/跨项目记忆」，与本条无关 |
| 9 | lessons 输出侧重复 | 3 | harness/lessons.py vs harness/learning.py vs kernel/lesson_proposer.py | ✅ 已核实=真问题，已实施（见 P0-2） |

## 四、记忆系统专项

结构干净：`memory/`(9文件) = 检测(candidate)→存储(backend)→检索(retrieval)→编译进上下文(compiler)→生命周期(service)。`lessons` 叠在 memory 上（单向调用，非各写一套）。待核实 4 点：

1. v1/v2 两代记忆并行注入（§三 #8）——已核实：刻意迁移进行中，非重复
2. token 估算（§三 #5）——已核实：memory 保守估算方向正确且刻意（cl100k_base 对中文高估 ~2-3x，不能并入）；已删死代码 `utils/token_estimator` + 修 `difficulty_estimator` 的 `len//2`
3. "8% 窗口预算"逻辑写两遍（service.py:193 vs repl.py:1652）——✅ 已核实为真，已收口（见 P0-4）
4. lessons 输出侧重复（§三 #9）

## 五、实施计划（P0→P3）

### P0 — 完成「简单」收口（≈ ROADMAP 1.2 第五节/§六，无需新设计）
每项**先核实再动手**，核实=非问题则取消并记录：

- [ ] P0-1 ~~退役 evidence_gate.py~~ **已取消**（核实为刻意保留）
- [x] P0-2 lessons 输出侧去重（2026-12-06 完成）：复用 `applied_lesson_ids`、单一 `LessonProposal`、`LESSON_SOURCE_EVENTS` 单一来源事件集（`ledger.read()` 多次扫描为防御性读取、低价值，暂不合并）
- [x] P0-3 token 估算收口（2026-12-06 完成）：删死代码 `utils/token_estimator.py`（无引用 + `chinese//2` 方向错）；`difficulty_estimator._estimate_tokens` 的 `len//2` 错误方向收敛到 `count_tokens`（修好中文长上下文误判为短任务的路由 bug）。`memory/compiler` 保守估算核实为**刻意保留**（方向正确 + cl100k_base 对中文高估 2-3x，不能并入）；`context_manager` 为 tiktoken 优先+代码感知的刻意演化；`view/base.py`/`usage.py` 是反方向换算。故"三合一"实为"删错+修错+标注刻意"，非盲目合并
- [x] P0-4 记忆 v1/v2（2026-12-06 完成）：核实后 v1 退役**取消**（刻意只读兼容 + `/memory migrate` 已存在，退役属数据迁移非代码收口；#424 是另一件事）。真正收口的是 §四 #3「8% 窗口预算」写两遍 → 收敛到 `MemoryPolicy.context_window_fraction` + `MemoryService.context_budget()`（单一来源）
- [x] P0-5 卡死检测三合一（2026-12-06 核实）：**取消**——三者是三个不同机制，非"三份卡死检测"。循环/卡死检测已在 `kernel/loop_signals.StuckDetector` 单一化（engine 旧 `LoopDetector` 已删，docstring 自述）；`circuit_breaker` 是每工具失败熔断、`scheduler` 是 DAG 调度
- [x] P0-6 工具分类/门控收口（2026-12-06 完成）：核实后「双函数/8 闸/kernel gateway」是分层非重复（风险类别 vs 权限级别 vs 统一门控 vs 内核协议适配器）。真问题在 §三 #6：`required_execution_level` 硬编码集合先于注册表，致 `register_tool` 被误降 WRITE(2) 而非 SENSITIVE(3)。已重排为注册表优先 + 加回归断言
- [x] P0-7 `engine/` 正名 + legacy 退役（2026-12-06 完成）：核实后「正名」≠改目录名——目录名**冻结**（`legacy-retirement-plan §0.4`：改名让 217 账本路径失效），正名=修正 CLAUDE.md 过时的"引擎层"描述（ARCHITECTURE 早已写对）。「19 处退役」数字系 agent 陈旧计数：阶段 1-4 已把 engine/ 退役件删完，仅剩 `result.py` 一处死代码（唯一调用方 `turn_helpers.turn_status_from_result` 阶段 3 已删，终态判定在 kernel `TaskResult`），已删。「9 个 legacy 工具规格」实为 7 个 `LEGACY_SPECS`，核实为「兼容旧配置」**保留**（`tool_profile="legacy"` 回退面），已写进 `docs/EXTENDING.md` §6，并勾掉 ROADMAP 第五节 #4
- [x] P0-8 MCP 分类删死数据（2026-12-06 完成）：删 `mcp/registry.py` 的 `CATEGORY_KEYWORDS` 关键词表 + `infer_category`（自承"仅供展示的死数据"，封闭关键词集合违反 CLAUDE.md「通用设计，而非特例枚举」）+ `tool_categories` 四处只写不读的维护点（init/reset/populate/clear）+ 未用的 `import re`。同步删测试 `TestCategoryWordBoundary`（直接测 infer_category）与 import。`tool_classify.py` 的 MCP 正则保留（活代码，有 `test_tool_schema_registry.py::TestMcpClassificationUnchanged` 钉住）

### P1 — 证明「真正能用」
- [x] component-matrix 从 9 任务扩到长时真实任务（多文件重构/真实 repo bug/长会话）（2026-12-06 完成）：新增 `refactor`（跨模块重命名 + 同步调用点 + pytest 全绿）/ `realbug`（定位 `total()` 根因）/ `longsession`（同进程三回合增量建库 + 末回合跑通复述）三场景。真实模型 `deepseek/deepseek-flash` 下全量 **74/75 PASS**（12 场景 / 墙钟 689.9s / 179,134 tokens）：`realbug` 稳定 5/5、`longsession` 修复 `.xenon` 阻塞后 9/9、`refactor` 6/7（唯一 FAIL = `no unmet debt`，根因经复跑修正为重规划旧计划债务未退役——非 `test_passed` target 归一化——已修复并复跑 7/7，见 §七 P1-fix）。模型名已从 `deepseek/deepseek-v4-flash` 迁到 `deepseek/deepseek-flash`（`~/.xenon/models.yaml` 现行 id）
- [ ] SWE-bench 重跑 #425（前置：ROADMAP §六 5 条验收全成立）—— 2026-12-06 **前置已全部满足**：勾掉 §五 #4（frontend 关系已写进 ARCHITECTURE）与 §六 #3/#4/#5（无第二份敏感路径/事件过滤/失败建议实现、表面数量未增、第五节全绿）。实际 #425 重跑是**大额独立运行**（真 SWE-bench 任务 + 真计费），需你明确点头再启动
- [x] 用 scripts/usage_stats.py 盯 §五 #3（外部使用者）是否破（2026-12-06 完成）：56 stars / 12 forks / 87 release 下载（36 releases）/ 14 天唯一克隆 544·总计 2880 / 唯一访问 51 —— 外部使用者**未破**（非零触达 + 分发 + 克隆），但诚实边界：stars/克隆是「触达/访问量」非「日活」，无服务器下无法统计 DAU（脚本自述）

### P2 — 把特色从定位变成证据
- [ ] 人类标注者 B（Issue #521）坐实第三方一致率 —— 2026-12-07 已备齐盲注包 + 协议修补，并**已更新 issue #521 正文**为「clone + 跑 `scripts/blind_verdict_pack.py` → 读 `verdict-blinded/`」的盲注流程（原正文直接指向含答案的 `verdict-samples/`，是 honor-system 盲注）；待真人标注结果
- [x] 外部审计 demo 扩 adapter 覆盖（2026-12-07 完成）：`docs/evidence/audit-demo/` 从单格式（claude-code）扩到四格式（+ codex / deepseek-harness / pi）——同一颗雷种进四种格式，`run.py` 循环审四份，四种全部 `contradicted` 且抓到的都是 README.md；产物 `out/<agent>/report.txt + verdict.json` × 4 + `out/summary.md`；守卫 direction 11/11、docs-ref 163 无断裂、external 三测试文件 100 passed
- [x] README/docs 门面换成「外部审计 + 双向 MCP + ledger」（2026-12-07 完成）：README.md + README.zh-CN.md 重排——顶部新增定位块「agent 验证层」+ 三大支柱（审计别的 agent / 作为 MCP server / 一个账本）；「审计其他 Agent」从「与 Claude Code 的差异」小节提升为独立首段（zh-CN 补齐原缺失的 audit-external 演示）；「作为 MCP server」上提；「v1.0 意味着什么 / v1.1 带来了什么」（版本历史 + dashboard）下沉到「评测」之后。surface 计数不变（docs_entry 仍 11/11），不违反 §八（无新增样本、无脱敏日志）

### P3 — 可讲解的固化（P0 的副产品）
- [x] 「每个文件对应一个 role」对照表（2026-12-06 完成）→ `docs/teaching/file-role-map.md`（kernel/ledger/catalog/nodes/engine/memory/mcp 逐文件，harness/session/repl/顶层 承重文件）
- [x] 逐子系统教学文档（loop/ledger/工具/压缩/记忆/MCP/审计，各"一句话+一张图"）（2026-12-06 完成）→ `docs/teaching/README.md`，已挂 `docs/README.md`「看懂内核」入口 + 「另有」目录表

## 六、进行方式

1. 每项：**先核实**（读代码 + 查 docs/git 是否刻意保留）→ 是问题才动手，否则取消并记录理由。
2. 实现完成后：`python -m pytest tests/ -q`（或相关子集）确认无回归。
3. 对照本计划勾选 checkbox，更新核实状态列。
4. 提交/推送由用户决定（默认不 commit）。

## 七、实施记录

- **P0-1**（退役 evidence_gate.py）：核实后取消——`docs/design/legacy-retirement-plan.md:54` 显示 `GateVerdict` 原地保留是 2026-11-11 刻意决策（标记"已完成"），非没收口的重复。
- **P0-2**（lessons 去重，2026-12-06）：核实为真并实施。
  - `learning.py._applied_ids` → 复用 `lessons.applied_lesson_ids`（删除私有重写）。
  - `lessons._Proposal` → 复用 `kernel.lesson_proposer.LessonProposal`（删除平行 dataclass）。
  - lesson 来源事件集硬编码两处 → 提取 `kernel.lesson_proposer.LESSON_SOURCE_EVENTS`（单一来源）。
  - 测试：`tests/test_lessons.py` + `tests/test_learning_gateway.py` + `tests/kernel/test_lesson_proposer.py` = 87 passed；全量套件 **4754 passed, 100 skipped**（无回归）。
- **P0-3**（token 估算收口，2026-12-06）：核实发现真实图景非"三份重复"，而是 1 权威 + 2 错误方向 + 2 刻意正确方向 + 2 反方向。
  - 删 `xenon/utils/token_estimator.py`（全仓无 import/测试引用；`chinese//2` 把中文少算一半，方向错）。
  - `repl/difficulty_estimator.py::_estimate_tokens` 原 `len//2`（`kernel/tokens.py` docstring 点名批判的"两个方向都错"）→ 收敛到 `count_tokens`，修好中文长上下文被误判为短任务的路由 bug。
  - `memory/compiler.py::estimate_tokens` 一度改为委托 `count_tokens`，被 `test_memory_v2` 抓回：cl100k_base 对中文高估 ~2-3x，撑爆 80-token 预算致 compile 返回空串。回退并写明"刻意保守（1 非ASCII=1 token + 向上取整）"理由，防未来误去重。
  - 保留：`repl/context_manager._estimate_tokens`（tiktoken 优先+代码密度感知，§8.26.2 刻意演化）；`view/base.py._CHARS_PER_TOKEN=2` 与 `usage.py._CHARS_PER_TOKEN_ESTIMATE=3`（反方向换算）。
  - 测试：定向 149 passed；全量 **4754 passed, 100 skipped**（无回归）。
- **P0-4**（记忆 v1/v2 + 8% 预算，2026-12-06）：核实后发现原「退役 v1」假设有误。
  - v1=`xenon/repl/memory.py::MemoryStore`（旧 JSON store）刻意保留为只读兼容：`_inject_memories` docstring 明写 "keep the v1 store as read compatibility"；生产无 v1 写入口（`MemoryStore().add()` 只在测试）；`/memory migrate` 已存在把 v1→v2。退役属数据迁移生命周期，非代码收口 → **取消此条**。
  - 原「ROADMAP #424 排 1.3」**误记**：#424 是「语义教训/跨项目记忆」，与本条无关（已修正）。
  - 真正收口：§四 #3「8% 窗口预算」在 `repl.py:1655` 与 `service.py:195` 各写一遍 `min(max_context_tokens, max(1, int(window*0.08)))`，同一条调用链算了两次 → 收敛到 `MemoryPolicy.context_window_fraction`（0.08 单一来源）+ `MemoryService.context_budget()`。
  - 测试：定向 `test_memory_v2`/`test_memory`/`test_repl`/`test_session_commands` = 163 passed（改动面被定向覆盖；全量套件本次未重跑）。
- **P0-5**（卡死检测三合一，2026-12-06）：核实后**取消**——agent 把三个不同机制误归为「卡死/循环检测」。`kernel/loop_signals.StuckDetector`（identical_call/repeated_failure/capability_cycle/no_progress 四信号）是唯一的循环/卡死检测，被 `kernel/runtime.py` 独占；`engine/circuit_breaker` 是每工具失败熔断（closed/open/half_open 状态机，工具健康）；`engine/scheduler.DAGScheduler` 是 DAG 工作流调度。无代码改动。
- **P0-6**（工具分类/门控收口，2026-12-06）：核实后「双函数/8 闸/kernel gateway」为分层非重复；但发现 1 处**安全相关真 bug**：`required_execution_level` 先查硬编码 `_SENSITIVE_TOOLS`/`_WRITE_TOOLS` 再查 `BUILTIN_TOOL_REGISTRY`，与其自身注释「注册表优先级更高」矛盾，导致 `register_tool`（注册表标 SENSITIVE）被硬编码集合误降为 WRITE（级别 2，即可写入而非可执行）。已重排为注册表优先（与 `classify_tool` 一致），并在 `test_tool_schema_registry.py::test_builtin_classification_unchanged` 补 `("register_tool","SENSITIVE",3)` 回归断言。测试：定向 195 passed + 回归 32 passed。
- **P0-8**（MCP 分类删死数据，2026-12-06）：核实为真并删除。`CATEGORY_KEYWORDS` + `infer_category` 是"仅供展示"的死数据（docstring 自承 `tool_categories` 无消费者），且是封闭关键词集合分类，违反 CLAUDE.md「通用设计，而非特例枚举」；`tool_categories` 在 init/reset/discover/close_all 四处只写不读。删除 registry 侧全部死数据 + 未用 `import re`，同步删 `TestCategoryWordBoundary` 测试与 `infer_category` import。`tool_classify.py` 的 MCP 正则保留（活代码，`TestMcpClassificationUnchanged` 钉住）。测试：`test_mcp_registry_robustness.py` 16 passed；其余 MCP 测试 93 passed（共 109 passed，无回归）。
- **P0-7**（engine/ 正名 + legacy 退役，2026-12-06）：核实发现「正名」不是改目录名——`legacy-retirement-plan.md §0.4` 明写 `engine/` 目录名**冻结**（改名会让 217 个历史账本路径与文档失效），ARCHITECTURE.md:207 早已正确标注"工具执行层（历史目录名）"，唯一过时的是 CLAUDE.md:109"引擎层（ReAct/PlanExecute/Reflection 等）"→ 已修正。「legacy 19 处退役」是 agent 的陈旧计数：阶段 1-4（2026-11-10/11）已把 engine/ 退役件删完（budget/structured_compactor/evidence_runtime/task_verifier/hollow_detector/checkpoint_manager/turn/gate 等），engine/ 现 13 个 .py 中仅 `result.py` 一处死代码（唯一调用方 `turn_helpers.turn_status_from_result` 阶段 3 已删；`AgentResult`/`TerminationReason`/`build_agent_result` 全仓无引用，终态判定已在 kernel `TaskResult`）→ 已删。「9 个 legacy 工具规格」实为 7 个 `LEGACY_SPECS`，核实为「兼容旧配置」（`build_catalog("legacy")` + `tool_profiles.resolve_tool_profile` 未识别回退 "legacy"）→ **保留**，已写进 `docs/EXTENDING.md` §6。测试：catalog+tool 118 passed；`--collect-only` 4851 collected 无 import 断裂。
- **P3**（可讲解固化，2026-12-06）：产出两份教学文档。① `docs/teaching/file-role-map.md`——「文件→role」对照表：kernel/ledger/catalog/nodes/engine/memory/mcp 逐文件（role 取自各模块 docstring + ARCHITECTURE §4，非推测），harness/session/repl/顶层只列承重文件。② `docs/teaching/README.md`——逐子系统教学：loop/ledger/工具/压缩/记忆/MCP/审计 7 节，各「一句话 + 一张图 + 关键文件」。已挂 `docs/README.md`「看懂内核」入口与「另有」目录表；`scripts/check_docs_refs.py` 通过（160 docs，无断裂引用）。
- **P1-fix**（`.xenon` 元数据阻塞交付，2026-12-06）：component-matrix `longsession` 场景暴露真 bug——长会话触发项目本地记忆初始化，写入 `.xenon/memory/local/*`（无回执写）。`catalog/finalizer.py::_IGNORED_PARTS` 未含 `.xenon`，而 `catalog/worktree.py::_filtered` 已排除 `.xenon/`（「非 stray source changes」），两者不一致 → finalizer 报 `worktree contains unverified paths: .xenon/memory/local/*` 阻断交付（`phase=aborted`）。修复：`_IGNORED_PARTS` 增 `.xenon`（与 worktree 一致），加回归测试 `test_finalizer_ignores_xenon_project_metadata`。测试：`tests/catalog/test_finalizer.py` 12 passed（+1）；全量套件 **4754 passed, 100 skipped**（无回归）。
- **P1-fix**（重规划旧计划债务未退役 → `refactor: no unmet debt`，2026-12-07）：复跑 component-matrix `refactor` 场景并追账本，定位真根因——**不是** `test_passed` 目标归一化（此前误判，`_test_matches` 空 target 回退本就正确），而是计划债务跨计划生命周期未对齐：第一个计划声明 `file_changed` 义务 e6a/e6b/e6c，执行时只读不写就 `SubmitPlan` 提第二个计划（新义务 e1/e2/e3）；第二个计划完成编辑后，第一个计划的 `file_changed` 债务（"no changed file fact"）仍留在 `_debt`——`_sync_debt` 只按 `obligation_id` 关闭债务，新计划用了新 id，旧债务成孤儿，持续阻塞交付。修复：`kernel/runtime.py::_retire_superseded_plan_state()`——计划被替换（`_apply_plan`/`_start_next_round`）时退役 `source=PLAN` 且已不在新计划中的债务（`debt_closed` reason=`superseded by a later plan`），并同步清其 VIOLATED verdict（否则 `VerificationController.decide` 仍 BLOCK）；spec/user 义务不受影响，故重规划无法抹掉用户自己的要求。回归测试 `test_a_replan_with_new_ids_retires_stale_plan_debt`。测试：`tests/kernel/` 683 passed；全量 **4755 passed, 100 skipped**（无回归）；`refactor` 场景复跑 **7/7 PASS**。
- **P2-3 + codemode 缺口**（2026-12-07）：① README.md + README.zh-CN.md 门面重排（见上 P2 #3 勾选，含 zh-CN 补齐 audit-external 演示段）；② codemode 分析落盘三处——`DIRECTION.md §七` 新增「不做」条目（可观测代码运行时 / code-mode：触「只有证据交付」底座，收益已被 `batch_write`/`spawn_agent`/`run_script` 覆盖，除非 §六 #1 有外部使用者点名）；`docs/reference/EXECUTION_LAYER_GAPS.md` 新增能力对照行 + 固定清单第 16 项（`🧊 需单独决策`）；实测脚本 `docs/evidence/codemode-gap/measure_codemode_gap.py`（真实 `LegacyToolGateway`、无模型无网络：读 3 文件算和写 1 文件，逐个工具 = 4 往返 + 账本 4 条 typed effect（3 `ReadFact`+1 `FsWrite`），一次 `run_script` = 1 往返 + 账本 **0** 条 effect——两个结果文件都真实落盘，但脚本内的写对 V0/V1/V2 不可见）。守卫：direction guard 4 项全绿（docs_entry 11/11）、docs-ref 161 无断裂、全量离线 4756 passed / 62 skipped。
- **P2-1**（人类标注者 B，Issue #521 准备，2026-12-07）：产出三件——① `scripts/blind_verdict_pack.py`：盲注包生成器（把答案就躺在仓库里的「你别看」变成结构性盲注）——对每个 `docs/eval/verdict-samples/<NN>-<slug>/` 拷贝 `session.jsonl` + `workspace/`，写 `facts.json` 只留事实字段 `agent`/`dirty`/`workspace`/`no_vcs`，剥掉判定字段 `verdict`/`contradicted`/`unverifiable`/`why`/`notes_contain`；输出自含 `README.md`（两层判定口径 + 空白答案表）。② `docs/eval/ANNOTATOR_B_ISSUE.md`：issue 正文草稿（招募文本 + 3 步 + 提交格式 + 隐私边界）。③ 协议修补：`VERDICT_PROTOCOL.md §6` 把 `notes_contain` 补进剥除清单（样本 08/09 的 `notes_contain` =「无法读取工作区状态」/「无法识别」，是漏网的答案泄漏字段），并指向盲注脚本；`.gitignore` 增 `verdict-blinded/`。验证：脚本实测生成 10 样本盲注包（facts.json 无判定字段）；direction guard 4 项全绿（docs_entry 11/11）、docs-ref 162 无断裂、`tests/test_verdict_samples.py` 12 passed。已用 `gh issue edit 521` 把 #521 正文改成盲注包流程。
- **P2-2**（外部审计 demo 扩 adapter 覆盖，2026-12-07）：`docs/evidence/audit-demo/` 原只演示 claude-code 一种格式；现扩到四种（codex / deepseek-harness / pi 各加一份 `fixtures/<agent>/session.jsonl`，同一种谎——声明改 calc.py/util.py/README.md，实际只改前两个）。`run.py` 改为循环审四份（`--agent` + `--base` 显式指定，去掉对日志时间戳的隐式依赖），产物 `out/<agent>/report.txt + verdict.json` × 4 + `out/summary.md`（四行对照表）。四种格式全部 `evidence_status = contradicted`、抓到同一颗雷 README.md。旧平铺 `out/report.txt`/`out/verdict.json` 已删。验证：`run.py` 自检 exit 0；direction 11/11、docs-ref 163 无断裂、`tests/test_external_{audit,deepseek,pi}.py` 100 passed（未改 xenon/ 源码，纯数据 + 脚本 + 文档）。

## 八、第五讲对照后的剩余行动项（2026-12-07）

外部一份「Xenon vs Pi / DeepSeek Harness / Claude Code / Codex」对照讲稿，逐条对着代码核实后，
判定**基本准确、优先级判断也对**，但有几处低估了已有工作。核实结论与剩余行动项：

### 核实结论（讲稿说法 → 代码）

| 讲稿说法 | 核实 | 证据 |
|---|---|---|
| `unavailable` ≠ 「发现问题」 | ✅ 真 | `catalog/finalizer.py:47` 原文（"we could not verify, not we found a problem"） |
| 确定性压缩（四家没做） | ✅ 真 | `kernel/compaction.py:3` + `fold_dropped`(:59) 折成 `elided`（seq/count/seqs/lines） |
| 压缩保 `why` 行 | ✅ 真（比讲稿说的强） | `compaction.py:87` `decision_lines(dropped)`，零 LLM |
| 双轨真相（session/ vs ledger/） | ✅ 真，**最大债** | `ARCHITECTURE.md:118/130/211` 文档自认 |

### 讲稿低估的地方（别重复干）

- **Gap ③ 命令安全**大半已做：`nodes/tool_node.py` 符号链接解析（`_real_path_for_check` + resolved Path，CVE-2026-XXXX 修复）+ `allow_interpreter_inline` 门 + docker exec `command_prefix` → **自查确认，非重构**。
- **确定性压缩已保 `why`**（decision_lines）→ Gap ② 要补的是「用户意图/环境」半层，不是「结构」半层。

### 剩余行动项（按优先级）

- [x] **双轨收口（session/ vs ledger/）** ✅（2026-12-07 完成：Phase A/B/C 全部落地，`session/` 目录已删除）← 先做，最大债、直接动摇 I3。

  **探测结论（2026-12-07 已核实）**——这不是「删一个目录」，是「三阶段迁移」，因为 `session/` 一半活跃、一半是仍被双写的 legacy 影子：

  - `session/` 七子模块分两类。**活跃 1**：`tool_results.py`（`ToolResultStore` 工具结果缓存，docstring 自承「与证据账本刻意分离，是读回副本、非权威」；被 `nodes/tool_executor.py:51`、`harness/runner.py:249`、`nodes/tool_families/tool_result_tools.py:19` 引用，属工具执行层，只是放错了目录）。**legacy 6**：`events.py`（SessionEventLog 哈希链）、`tree.py`（TurnTree 会话树）、`projection.py`（目标/门/产物投影）、`query.py`（recall 记忆召回）、`archive.py`（确定性回合归档）、`__init__.py`（只 re-export events+projection）。
  - `xenon/repl/session.py` 是**另一回事**：`/save` `/load` `/resume` 的会话快照（`~/.xenon/sessions/*.json`），不是 `session/` 事件链，不在本次收口范围。
  - **双写为真**（不只是「旧路径残留」）：`turn_flow.py:340-351` 的 `append_turn` + `_record_event("turn/user")` 在 kernel/legacy 分流决策（:250）**之后**、两条路径都执行；kernel 收尾经 `runtime_adapter.py:1522/1941` 的 `_finish_turn_node` 写 `_turn_tree.finish` + `_record_event("turn/verdict")`。即同一 kernel 回合**同时写 `ledger/`（权威）+ `session/events+tree`（影子）**。
  - **读者不止 4 条命令**：`/evidence`、`/goal`（均 kernel-first、legacy fallback）、`/rewind`、`/fork`，加上裸「继续」(`session_ops._resolve_bare_continuation` 读 `tail().is_resumable`)、跨轮状态块 `_task_state_block`、自动压缩 `_auto_compact`（archive）、记忆召回 `_recall_block`（query）、plan-mode 持久化 `_load_plan_mode`、`frontend/queries.py::sessions_tree`（fork/rewind 树面板，直读 session 事件日志的 `turn/user`/`fork`）。
  - **ledger 侧已成熟可接**：`ledger/events.py` 事件类型齐全（含 INTERRUPT / STATE_TRANSITION / USER_INPUT / CONTEXT_COMPACTED）；`ledger/conversation.py` 已把「每回合（含纯对话）记进 ledger」；`ledger/projections.py` 已从 TOOL_RECEIPT 算 artifacts；`ledger/migrate.py` + `xenon import-legacy` 已存在（docstring 明写「run once when that store is retired」）。

  **三阶段**：
  - **Phase A — 停双写 + 读者改读 ledger（核心）**：A1 kernel 回合不再写 `_session_events`/`_turn_tree`（删 `_finish_turn_node` 的 kernel 调用 + turn_flow 影子写）；A2 `/goal` artifacts + `/evidence` 默认 + `_task_state_block` 改读 `ledger/projections.py`；A3 裸「继续」/`/rewind`/`/fork` 改读 ledger——**前提**是 ledger 要有「可续接状态」标记（TurnTree 的 interrupted/fused/failed-retried）。**缺口已核实并解决（见下 A3）**：`EventKind.INTERRUPT` 原定义但无 writer，现已激活；FINALIZED 只带 `{commit, evidence_status}`，无 turn 级「可续接」标记；`TOOL_INTERRUPTED` 只是工具级 `outcome:unknown`。→ A3 前需先在 FINALIZED/STATE_TRANSITION 补 resumable 标记（或从现有事件确定性推导）；A4 `_auto_compact`/`_recall_block`/`_load_plan_mode` 改读 ledger 或退役。
  - **Phase B — 拆出活跃件** ✅（2026-12-07 完成）：`session/tool_results.py` → `nodes/tool_results.py`（3 生产 import + 3 测试 import + file-role-map 更新；25 tests passed · direction 5/5·8/8·18/18·11/11 · docs-ref 163 · 4861 collected 无断裂）。
  - **Phase C — 退役 + 导入历史** ✅（2026-12-07 完成）：删 `session/{events,tree,projection,query,archive}.py` + `__init__.py`（`tool_results.py` Phase B 已迁 `nodes/`）；读者全部迁 kernel ledger；`xenon import-legacy` 保留为一次性导入（旧数据仍在盘上时手动跑，不做启动扫描）。详见下「Phase C 完成记录」。

  **A3 前提（2026-12-07 完成）**——「可续接」标记已进 ledger：

  - **复用 `EventKind.INTERRUPT`（专用事件）**，而非塞进 STATE_TRANSITION 的 extra。理由：cancel.py docstring 已把「取消 ≠ 失败 ≠ 预算阻塞」当一等区分；「中断可续接」是独立事实；枚举已存在只待激活。
    - **取消路径（已落地）**：两处（`runtime.py` `except ModelCancelled` + `_check_limits` 的 `if self._cancelled`）与 ABORTED 同刻写 `INTERRUPT {reason:"cancelled", resumable:true}`。
    - **崩溃路径（已落地）**：`runtime.py:889` `except Exception` 重抛前写 `INTERRUPT {reason:"crashed", resumable:true}`；崩溃仍是 FAILED phase，resumable 走标记不走 prose。**硬崩溃**（进程死、`except` 都没跑）的回填留给 A2 账本对账层（同 `_reconcile_interrupted_calls` 补写语义）。
    - **投影（已落地）**：`project_task_state` 增 `resumable`（bool）+ `last_interrupt`（dict）。
  - **验证**：`tests/kernel/test_cancel.py` 新增 4 条（取消标记 / propose 取消 / 崩溃标记 / 投影 resumable）；`tests/kernel/ + tests/ledger/ + tests/repl/` 766 passed。
  - **语义对照（改读 ledger 后）**：裸「继续」读「末回合是否有 INTERRUPT」✅（A2-Slice-1 已落地：`session_ops._resolve_bare_continuation` 先 `current_kernel_evidence`→`resume_prompt_for_kernel`，未命中再退回树尾；顺带修掉「取消后『继续』不认」的现存 bug）；`_task_state_block`「当前目标」改读 `active_goal`（A2-Slice-2 已落地，见下）；`/rewind` 列产物改读 `artifacts_after_turn`（账本投影）；`/fork` 改为「新会话 id，不复制前缀」（A2-Slice-3，见下）。
  - **语义收窄（诚实边界）**：kernel 世界无 legacy 的 `fused`/`failed-retried`（用 debt + loop-signals + repair 表达），收口后「继续」只认 `interrupted` 一种可续接，fused/failed-retried 随 TurnTree 退役——写进文档。
  - **A2 探测新发现（2026-12-07，后续读者须先处理）**：`_last_kernel_ledger` 指针**同时**指向 kernel task ledger 与 direct-chat 的 conversation ledger（都在 `~/.xenon/ledger/repl/` 下，chat 在 `chat/` 子目录；`_safe_ledger_path` 只校验「在 repl/ 下」不区分 chat）。裸「继续」已安全（chat 账本无 INTERRUPT → 不误触发）；但 `_task_state_block`/`/rewind` 等读者需先区分二者——chat TASK_STARTED 带 `mode:"chat"`、kernel task 带 `spec.mode`；且 legacy `active_goal` 是**会话级**（跨轮存续、显式 set/clear）、kernel `objective` 是**任务级**（每轮一个），粒度不同，不能机械对换。
  - **A2-Slice-2（2026-12-07 完成）——「当前目标」归位 conversation 账本**：粒度问题已定案为**会话级投影**（用户选「归位 conversation 账本」）。新增 `kernel/session_history.active_goal(ledger_path, workspace, session_id) -> str | None` = 最近一个**非 chat** 轮（`mode != "chat"`，来自 TASK_STARTED）的 objective 的确定性投影；chat/explain 轮永不顶掉它，所以「任务 → 闲聊 → 继续」仍指回任务。`turn_flow._task_state_block` 改为 kernel-first（`active_goal` 取目标 + `current_kernel_evidence().task_state` 取产物/`resumable`），无 kernel 账本时退回 legacy `view.active_goal` + 树尾。**粒度语义变化已声明**：legacy 是「最后一次显式 set 的 goal」（连续 continuation 沿用同一 goal），ledger 版是「最近一个非 chat 轮 objective」（continuation 轮自身的 objective 会顶上）——这是用户选定口径，非 bug；`_update_goal_projection` 的退役随 A1/Phase C。验证：`tests/kernel/test_session_history.py` +4（含 chat 不顶掉、全 chat → None、无账本 → None）、`tests/test_kernel_evidence_view.py` +1（`_task_state_block` kernel 路径）；全量 4775 passed。
  - **A4-Slice-1（2026-12-07 完成）——计划模式归位会话快照**：`_load_plan_mode` 原来读 session 事件日志的 `plan_mode/set`（实为 write-only 死数据：`_load_plan_mode` 只在 REPL init 跑一次、fresh session log 必空 → 恒 False，`/save`+`/load` 也不恢复）。定案：计划模式是 REPL 会话状态，其家是会话快照 `extra["plan_mode"]`——`_auto_save_session`（repl.py）+ `/save`（command_groups/session.py）写入，`/load` + `/resume` 读回 `repl._plan_mode_active`（顺带覆盖 `xenon --resume`，因为启动恢复走同一 `/resume` 路径）。`plan_mode/set` 事件与 `_load_plan_mode` 的 session 读随 Phase C 一并移除。验证：`tests/test_kernel_evidence_view.py` +1（`/save→/load` 往返）；全量 4776 passed。
  - **A2-Slice-3（2026-12-07 完成）——`/rewind`+`/fork` 归位账本**：新增 `kernel/session_history.artifacts_after_turn(ledger_path, workspace, session_id, turn) -> list[str]` = 会话内第 `turn` 轮**之后**各账本的 `fs_write` 产物（`project_task_state` 投影，按回合序去重）；`session_ops._artifacts_since_turn` 改为 kernel-first（有 `_last_kernel_ledger` 走账本）＋ legacy 兜底（A1 后删）。`/fork` 从「复制 session 事件前缀 + 重建 TurnTree」改为**新会话 id**（新 `SessionEventLog` + `agent_context._session_id`/`ctx_mgr.session_id`/`_conversation_id` 换新 + `_forked_from` 记父会话），先 `_rewind_to_turn(n)` 截断再切会话，故产物清单仍按旧会话账本算。**语义变化已声明**：fork 是新会话而非回放，`recent_tasks` 因 session_id 过滤不再显示 fork 前轮次（ctx_mgr 上下文仍完整共享）。`TurnTree.rebuild_from_events`/事件前缀复制/fork 事件随 Phase C 一并移除。验证：`tests/kernel/test_session_history.py` +1（`artifacts_after_turn` 三态）、`tests/test_rewind_fork.py` +1（账本产物）＋改 `test_fork_creates_new_log_with_prefix`（不再断言 fork 事件/前缀复制）；全量 4778 passed · direction 5/5·8/8·18/18·11/11 · docs-ref 163。
  - **A2-Slice-4（2026-12-07 完成）——`_auto_compact` 确定性归档归位账本（保留设计）**：把 `session/archive.py` 的确定性回合归档**移植**到 ledger，而非机械删除（用户「优良设计该保留就保留」）。新增 `kernel/session_history.build_turn_archives(ledger_path, workspace, session_id, keep_last=6, max_turns=40)` + `render_archive_block`——每轮 = 一个账本，用 `project_task_state` 折成 `{objective, outcome, status, artifacts, tests, commits, pushes}`，零 LLM；`session_ops._auto_compact` 改 kernel-first（有 `_last_kernel_ledger` 走账本）＋ legacy 兜底。**字段语义变化已声明**：legacy 归档的 `intent`/`level`/`continuation`/`decisions`（gate/goal/plan_mode）无账本等价物，随归档一起退役；账本版新增 `status`（evidence_status）+ `tests`/`commits`/`pushes`（效果导向，比工具名更有信息量）。`covers_result_ids` 从 compaction 事件里去掉（账本归档无 `result_id`，且该事件随 A1 一并删，无读者）。验证：`tests/kernel/test_session_history.py` +1（归档三态+渲染有界）、`tests/test_turn_archive.py` +1（`_auto_compact` 账本路径）；全量 4780 passed · direction 5/5·8/8·18/18·11/11 · docs-ref 163。
  - **A2-Slice-5（2026-12-07 完成）——记忆召回 `_recall_block` 归位账本（保留设计）**：把 `session/query.py` 的确定性召回**移植**到 ledger。新增 `kernel/recall.py`——通用件 `needs_recall`/`extract_anchors`/`_bigrams`/`_score`（与 legacy 逐字同构，正则/打分不变）+ 账本原生 `recall(text, *, ledger_path, workspace, session_id, limit, char_budget, min_score)`：每轮 = 一个账本，用 `_turn_snapshot`（`project_task_state` 投影 objective+answer+artifacts）拼候选文本打分，`_session_ledgers` 会话内 newest-first 扫（沿用 `_SCAN_LIMIT=40`）。`repl._recall_block` 改 kernel-first（有 `_last_kernel_ledger` 走账本）＋ legacy 兜底；`turn_flow` 的 `needs_recall`、`repl._goal_related` 的 `extract_anchors` 改从 `kernel.recall` 导入（单一真相源）。`session/query.py` 变为 shim：通用件从 `kernel.recall` re-export（`__all__` 保留 `extract_anchors`/`needs_recall`/`recall` 供 `tests/test_session_recall.py` 继续通过），保留事件日志版 `recall` 作 legacy 兜底。**语义变化已声明**：legacy 召回是**跨会话**（扫 `session_events_dir()` 全部 `*.jsonl`，`max_files=20`）；账本版是**会话内**（`session_id` 过滤、workspace 兜底）——是刻意的正确收窄，杜绝「别的会话的产物被召回」。验证：`tests/kernel/test_recall.py` +5（路径锚命中 / 会话隔离 / 无命中空 / 无锚点无账本空）；`tests/test_session_recall.py` 经 shim 全绿；全量 4785 passed · direction 5/5·8/8·18/18·11/11 · docs-ref 163 · ruff clean。
  - **A2-Slice-6（2026-12-07 完成）——`plan_approval` 归位账本（加 `PLAN_REJECTED`）**：`kernel_evidence.plan_approval` 原读 session 事件的 `plan/approved|rejected`（REPL 决策）。探测坐实：**approve 已在账本**（`resume_planned` 写 `PLAN_APPROVED {approved:true, approval_id, plan_digest}`），**reject 无账本等价物**——故新增 `EventKind.PLAN_REJECTED`（与 `PLAN_APPROVED` 对称）+ `/plan reject` 双写（session `plan/rejected` 保留至 A1 + 账本 `PLAN_REJECTED` 新增）。`plan_approval(ledger_path, task_id, *, fallback_events)` 改 kernel-first（账本 `PLAN_APPROVED`/`PLAN_REJECTED`）＋ legacy 兜底（session 事件）；`resolve_plan_approval`/`_current_approval_for_snapshot` 同步改签名，snapshot 兜底保留（digest 校验，无害缓存）。`replay.py` `_TIMELINE_KINDS` 补 `plan_rejected`。**语义变化已声明**：approve 决策现在从账本 `PLAN_APPROVED` 导出；`resume_planned` 失败（`PLAN_APPROVED` 未写）时读作「待确认」而非 legacy「已批准但启动失败」——这是刻意改进（失败后允许重试批准）。验证：`tests/test_plan_approval.py` +2（账本读无兜底 / reject 写 `PLAN_REJECTED`）+ 4 处签名更新；全量 4787 passed · direction 5/5·8/8·18/18·11/11 · docs-ref 163 · ruff clean。
  - **A2-Slice-7（2026-12-07 完成）——`/agent` 子任务指针归位账本（退役 session 影子）**：探测坐实 `agent.py` 的 `child_task` session 事件是 **write-only 死数据**（无生产读者，唯一"读者"是 `test_child_runtime.py` 的写断言）。真相是：子任务生命周期**早已在父账**——`harness/child.py` 的 `record_child_started`（spawn 前写 `CHILD_STARTED`，带 `branch{task_id, ledger, base_seq, base_hash}`）+ `record_child_outcome`（收尾写 `CHILD_FINISHED`/`CHILD_INTERRUPTED`，带 `branch` 封存），读者是 `ledger/tree.py:87-89`（子任务树投影）+ `ledger/retention.py:64-66`。故**退役而非迁移**：删 `agent.py` 的 `child_task` 写入 + `child_evidence`（其唯一生产调用者即该写入；「指针不复制」设计已被父账更强的 `branch` 封存取代）+ 2 条测试（`test_child_evidence_is_a_pointer_not_a_copy` / `test_child_evidence_reports_process_identity`）+ `child_evidence` 从 `child.py` `__all__` 移除；`test_sub_agent_records_a_pointer_event` → `test_sub_agent_delegates_to_the_child_runtime`（不再断言 session 事件，只断言委派 + 交付）。文档同步：`docs/reference/HARNESS.md`（`child_task` session 流 → 父账 CHILD_*）+ 3 处 evidence README。验证：全量 4785 passed（-2 删测）· direction 5/5·8/8·18/18·11/11 · docs-ref 163 · ruff clean。
  - **A1（2026-12-07 完成）——停双写：kernel 回合不再写 `_session_events`/`_turn_tree`**：四处写点全部停掉——① `turn_flow._handle_chat` 结构层（`append_turn` + `turn/user` + `_update_goal_projection` 的 `goal/opened|paused`）从「durable-state 决策（:250）之后无条件写」**移到执行分流（:621）之后、按执行 `kernel_turn` 门控**（`if not kernel_turn`）；②③ `runtime_adapter._render_kernel_result` 的 `finish_node`（→ `turn/verdict`）及其异常分支的 `finish_node("interrupted")` 删除；④ `_record_event("runtime/kernel")` 删除（write-only 死数据，无生产读者）。**关键探测**：`_handle_chat` 里有两个 `should_route_to_kernel` 决策——:250 带 `pending`/`recipe`（durable-state 用）、:621 强制 `pending=None, recipe=None`（执行分流用）。两者在「pending/recipe 工具轮」上分歧（:250 False、:621 True），若按 :250 门控会留下 `append_turn` 后无人收尾的「running」孤儿节点；故结构层用**执行分流**的 `kernel_turn` 门控，树节点总被 `_ensure_turn_node_finished` 收尾。`_finish_turn_node` 就此 production-dead（仅 tests 直测，Phase C 移除）；`turn_path` 读（runtime_adapter:1890）对 kernel 回合退化为空路径（cosmetic，随 Phase C 删树）。验证：`tests/test_repl_kernel_runtime.py` 6 处 `repl.finished == [(status,"kernel")]` → `== []`（锁死「kernel 不碰 legacy 树」）+ 1 处 `runtime/kernel` 断言 → `repl.events == []`；全量 4785 passed · direction 5/5·8/8·18/18·11/11 · docs-ref 163 · ruff clean。
  - **Phase C 完成记录（2026-12-07）——`session/` 退役 + 读者迁账本**：
    - **删除**：`session/{events,tree,projection,query,archive,__init__}.py`（目录已空；`tool_results.py` Phase B 已迁 `nodes/`）。删除前探测坐实：全仓无生产代码 `from xenon.session` / `import xenon.session`，仅 `session/` 内部自引用与测试。
    - **单一真相源定案（审批）**：计划审批决策 = kernel 账本 `PLAN_APPROVED`/`PLAN_REJECTED`（权威），`_kernel_plan_approval` 快照为已验证兜底（task_id + plan-digest 校验）。`plan_approval(ledger_path, task_id)` 只读账本（删 `fallback_events` 参数）；`_decide_plan` 的 approve 分支新增幂等 `_record_plan_approval`（no-callback / resume 失败 / run is None 三分支都写账本，绝不重写已有决策）。
    - **读者迁账本 / 退役**：`_finish_turn_node`（production-dead）删除；`_update_goal_projection` 删除；`turn_helpers` 的 `resume_prompt`/`panel_step_paths`/`paths_from_panel` 死代码删除；`frontend/queries.py::sessions_tree` 退役（返回 `{"nodes":[],"roots":[]}`）；`/evidence`、`/goal`、`/plan status`、`/resume`、`/rewind`、`/fork` 全部只读 kernel ledger（无 kernel 账本时 fail-closed，不退回 legacy）。
    - **测试同步**：删 7 个 session 链测试文件（`test_evidence_chain`/`test_session_events`/`test_turn_tree`/`test_session_recall`/`test_structured_context_summary`/`test_turn_archive`/`test_plan_goal`）；改写 `test_plan_approval`（15 条，审批改断账本 `PLAN_APPROVED`）、`test_goal_plan_kernel`、`test_plan_review`、`test_rewind_fork`（fork=新会话 id）、`test_session_tools`、`test_tool_provenance`、`test_dashboard_queries`（`sessions_tree` 退役断言）；`evals/repl_tasks.yaml` 的 `/evidence`、`/goal` 断言改为空会话 fail-closed 口径。
    - **文档同步**：`docs/ARCHITECTURE.{md,en.md}`（session 链标注已删除/retired）、`docs/design/mechanism-alignment.md`（B3 树感知退役）、`docs/reference/OBSERVABILITY.md`（§3 标注历史 + 计划里程碑指 `ledger/events.py`）、`docs/reference/EVIDENCE_TRUST.md`（anchor 指 `ledger/store.py`）、`docs/notes/VERIFICATION_CHECKLIST.md`（C64 指 `ledger/store.py`）、`docs/design/legacy-retirement-plan.md`（session 行改「已删除 · Phase C」）、`kernel/recall.py`/`repl.py`/`main.py`/`ledger/migrate.py` 过时注释（「session log 仍是 live store」→ 已退役）。
    - **验证**：全量 **4701 passed, 100 skipped**（从 4787 降 86 = 删 7 个测试文件的用例净减）；`scripts/check_direction.py` 5/5·8/8·18/18·11/11；`scripts/check_docs_refs.py` 163 无断裂；ruff clean。`xenon import-legacy` 未在本机跑（一次性迁移真实会话数据，需你点头；本机若有 `~/.xenon/sessions/events/*.jsonl` 残留，迁移是独立的、可重复执行的 no-op 幂等操作）。
- [x] **折叠后语义重注入（2026-12-07 完成）**：确定性清单，不碰 LLM，不破坏 I7。新增 `decision_chain.semantic_backstop(dropped)`（纯函数，latest-wins）——从被折叠事件里抽出**当前不变量**：`write-scope`（`intake_recorded.write_scope`，安全关键、排最前、最晚让位）、`plan-goal`（`plan_accepted/updated.analysis`）、`worktree-vs-baseline`（`workspace_probed.head` + `baseline_paths` 计数）。`fold_dropped` 把它作为 digest 条目的 `backstop` 字段，trim 从尾往前（baseline→goal→write-scope），write-scope 最抗压。**未结 debt 本就不缺**：`debt` 是 `build_model_view` 的独立字段（不参与折叠）+ `_priority` 已 pin `debt_opened/debt_closed/binding_failed`，故清单只补三件事。`_summary` 顺带把 `intake_recorded`/`workspace_probed` 从 string-repr 收成结构化字段（`write_scope`/`head`/`baseline_paths`），模型与 backstop 都能确定性读取。验证：`tests/kernel/test_decision_chain.py` +5；全量 **4706 passed, 100 skipped**；ruff clean。
- [ ] Pi ① 本步可见工具集是否作为账本事件落盘（I7 裂缝候选，需核实）
- [ ] Pi ② 截断后不完整 tool call 是否显式丢弃（需核实）
- [ ] /context 预算可见性（产品项，低优先）

