# Xenon 文档索引

四个目录，各管一件事。**新文档必须挂到下面某个表格里**，否则它就不该存在。

| 目录 | 装什么 | 判据 |
| --- | --- | --- |
| `docs/`（本层） | **入口**：上手、架构、安全、扩展、开发、路线 | 读一遍就能开始用或开始改 |
| [`docs/reference/`](reference/) | 运行时手册：一个能力怎么用、怎么配、怎么排障 | 用的时候要回头查 |
| [`docs/eval/`](eval/) | 评测协议、复现步骤、对比、外部 benchmark | 要**证明**什么的时候读 |
| [`docs/notes/`](notes/) | 历史与一次性记录：旧架构、旧实测、TTY transcript | 只解释「当时为什么这样」 |

另有 `docs/adr/`（架构决策记录，改内核前必读）、`docs/design/`（设计草案）、
`docs/evidence/`（原始验收记录，**逐字引用，不加工**）、`docs/articles/`、`docs/sections/`、
`docs/teaching/`（逐子系统教学 + 文件→role 对照表）。

## 入口（6 个概念）

| 想做什么 | 读这个 |
| --- | --- |
| **这份文档要往哪走、不做什么** | [DIRECTION](DIRECTION.md)（定位、三个接缝、6 个月反证条件、不做清单） |
| 验证架构迭代顺序、验收和逐轮审计 | [执行计划](design/verification-plan.md) |
| **装上并用起来** | [GUIDE](GUIDE.md)（英文快速上手）· [OPERATION_GUIDE](OPERATION_GUIDE.md)（中文操作手册） |
| **看懂内核** | [ARCHITECTURE](ARCHITECTURE.md)（[English](ARCHITECTURE.en.md)）· [ADR 0001 单一循环内核](adr/0001-single-loop-kernel.md) · [逐子系统教学](teaching/README.md)（一句话+一张图）· [文件→role 对照表](teaching/file-role-map.md) |
| **安全边界在哪** | [THREAT_MODEL](THREAT_MODEL.md)（工具输出当数据、沙箱后端、敏感路径三消费者） |
| **扩展它** | [EXTENDING](EXTENDING.md)（[English](EXTENDING.en.md)） |
| **改它** | [DEVELOPMENT](DEVELOPMENT.md) · [CONTRIBUTING](../CONTRIBUTING.md)（改动该落在哪、三个扩展点、可认领任务） |
| **接下来做什么、不做什么** | [ROADMAP_1.2](ROADMAP_1.2.md) |

## reference/ — 用一个能力

| 文档 | 管什么 |
| --- | --- |
- [SANDBOX.md](reference/SANDBOX.md) — 沙箱后端：能力、限制、配置（默认 `process` 不是安全边界）
| [MCP_SERVER](reference/MCP_SERVER.md) | Xenon 作为 MCP server 被别人调用：安装、注册、权限、排障 |
| [EXTERNAL_AUDIT](reference/EXTERNAL_AUDIT.md) | 审查别的 Agent（Claude Code / Codex / DeepSeek Harness / Pi / OpenHands / SWE-agent）的产出 |
| [AGENT_HARNESSES](reference/AGENT_HARNESSES.md) | 接进别的 agent：Pi（已实测）/ Claude Code / Codex / DeepSeek Harness（含插件市场，一条命令安装） |
| [HARNESS](reference/HARNESS.md) | `xenon exec` 无头入口：真实工作区、真实工具层、真实账本 |
| [OBSERVABILITY](reference/OBSERVABILITY.md) | 观测层设计（AgentOps）与维护者裁决 |
| [TRACE_TEE](reference/TRACE_TEE.md) | 留痕层：站在 harness 边界抄一份（不替换执行层），`xenon record` / `xenon closure` |
| [TUI](reference/TUI.md) | 交互界面：TS/Ink 前端与 Python 侧的分工 |
| [INTEGRATIONS](reference/INTEGRATIONS.md) | 给 Ark CLI / 安装脚本的稳定 CLI 契约（`--json`） |
| [AGENT_SKILLS](reference/AGENT_SKILLS.md) | 目录式 Skill 与旧 YAML 配方的兼容 |
| [MEMORY_SYSTEM_SPEC](reference/MEMORY_SYSTEM_SPEC.md) | 记忆系统 v2 |
| [TOOL_RESULT_CACHE](reference/TOOL_RESULT_CACHE.md) | 工具结果缓存 |
| [COMMAND_COMPATIBILITY](reference/COMMAND_COMPATIBILITY.md) | 哪些 shell 形状被识别、其余如何 fail-closed |
| [EVIDENCE_TRUST](reference/EVIDENCE_TRUST.md) | 证据链的威胁模型与可选锚定 |
| [EXECUTION_LAYER_GAPS](reference/EXECUTION_LAYER_GAPS.md) | 执行层完整度清单（每次真实任务后更新） |
| [RELEASE_ACCEPTANCE](reference/RELEASE_ACCEPTANCE.md) | 发版前重复验证的清单 |
| [ARK_PROVIDER](reference/ARK_PROVIDER.md) | 火山方舟 provider |
| [deepseek-guide](reference/deepseek-guide.md) | DeepSeek 缓存最佳实践（成本） |
| [LLMS_TXT_RETRIEVAL](reference/LLMS_TXT_RETRIEVAL.md) | `docs_fetch` 的 llms.txt-first 检索 |
| [GIT_HOOK](reference/GIT_HOOK.md) | git hook 自动安装 |
| [DEMO_SCRIPT](reference/DEMO_SCRIPT.md) | 90 秒演示分镜 |

## eval/ — 证明它

| 文档 | 管什么 |
| --- | --- |
| [XENON_EVAL_PROTOCOL](eval/XENON_EVAL_PROTOCOL.md) | 评测闭环：三个维度不合并成一个分数 |
| [VERDICT_PROTOCOL](eval/VERDICT_PROTOCOL.md) | 裁决准确性：三种判定、硬规则、样本格式、第三方标注流程 |
| [VERDICT_RESULTS](eval/VERDICT_RESULTS.md) | 10 条样本的机器判定 + 第三方标注表（标注未开始，数字待填） |
| [REPRODUCE_SWEBENCH](eval/REPRODUCE_SWEBENCH.md) | 复现 SWE-bench 盲测的完整步骤与踩过的坑 |
| [EXECUTION_BENCHMARK](eval/EXECUTION_BENCHMARK.md) | 本地真实模型 benchmark（不走 CI） |
| [XENON_BENCHMARK_CATALOG](eval/XENON_BENCHMARK_CATALOG.md) | 外部 benchmark 与内部回归的边界 |
| [AGENTIC_COMPLETION](eval/AGENTIC_COMPLETION.md) · [v2](eval/AGENTIC_COMPLETION_V2.md) | 多步编码任务完成率基准（预注册协议） |
| [COMPARISON](eval/COMPARISON.md)（[English](eval/COMPARISON.en.md)） | 与 Aider / Claude Code / OpenCode / Crush 的能力对位 |

## notes/ — 只解释过去

`docs/notes/` 里的文档都带 `历史文档（归档）` 标记，其中的路径描述的是**当时**的代码。
引用它们前先确认当前架构，别照着改。

| 文档 | 记录的是 |
| --- | --- |
| [EVENT_SOURCE](notes/EVENT_SOURCE.md) | 旧 `EvidenceLedger` 事件源（2026-11-10 退役） |
| [CLAIM_GATE](notes/CLAIM_GATE.md) · [AGENT_ENGINE_REFERENCE_REVIEW](notes/AGENT_ENGINE_REFERENCE_REVIEW.md) · [VERIFICATION_CHECKLIST](notes/VERIFICATION_CHECKLIST.md) | 多引擎时期（v0.9 之前）的实现与实测，已被 #202 拆除 |
| [EVAL_RESULTS](notes/EVAL_RESULTS.md) | 旧架构上的评测结果 |
| [PLAN_PANEL_TTY](notes/PLAN_PANEL_TTY.md) · [TTY_TRANSCRIPT_174](notes/TTY_TRANSCRIPT_174.md) · [TTY_TRANSCRIPT_189](notes/TTY_TRANSCRIPT_189.md) · [TTY_TRANSCRIPT_190_CORE](notes/TTY_TRANSCRIPT_190_CORE.md) | 特定 issue 的真实 TTY 记录 |
| [ISSUE_165](notes/ISSUE_165.md) | 「简单查询回答成技术文档」的根因分析 |
| [session-handoff/2026-12-01](notes/session-handoff/2026-12-01.md) | 一次长会话的交接页：现状、不变量、未完成项、下一步 |

## 维护规则

1. **一次移动，一次全绿**：`scripts/check_docs_refs.py` 会拦住指向不存在文件的引用；
   历史文档必须带 `历史文档（归档）` 标记（这也是它唯一的豁免方式）。
2. **新文档先挂表**：不给它一个位置，就别写它。
3. **证据不放这里**：验收输出进 `docs/evidence/`，逐字保留，不润色。
4. **不写版本号**：文档只写「当前是什么」，版本事实由 tag 与 CHANGELOG 承担。
