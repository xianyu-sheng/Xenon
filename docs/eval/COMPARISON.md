# Xenon vs Aider / Claude Code / OpenCode / Crush

> 中文 | [English](COMPARISON.en.md)

> 这是一份**实事求是**的能力对位表。✅ = 有，⚠️ = 部分 / 有限，❌ = 没有，— = 不适用。
> 评测时间 2026-07-08；Xenon 侧能力已按 v0.9.2 现状更新（2026-10-12）。
> **2026-11-12 更新**：Xenon 现在也能**作为 MCP server**（`xenon mcp-serve`，见
> [MCP_SERVER](../reference/MCP_SERVER.md)）；「空洞回答检测」一行改为已退役，与第 7 节一致。
> **2026-11-11 更正**：第 7 节 `HollowDetector` 与第 8 节 `BudgetManager` 所在模块已删除
> （L1 结构层退役）。当前唯一的验证链是内核 + 账本：空洞/完成度以回执与债务表达，
> 不做阻断式结构校验；保留的只有 `BudgetPhase` 枚举（位于 `repl/context_strategies.py`）。
> 两节内容保留为评测时的历史快照。
> 注意：闭源竞品（Claude Code / Crush）的内部实现不可观测，其 ❌ 应读作
> 「在我们能核实的公开信息中未见」，而非断言没有。

---

## 一句话总结

| 项目 | 一句话 |
| --- | --- |
| **Xenon** | **MCP + 多模型 + 单循环多阶段**，开源 terminal coding agent |
| [Aider](https://aider.chat) | 多模型 + git commit 循环，专注 repo 级编辑 |
| [Claude Code](https://claude.com/claude-code) | Claude + MCP 官方 terminal，闭源 |
| [OpenCode](https://opencode.ai) | 多模型 + 50+ provider，TUI，Go 写的 |
| [Crush](https://github.com/charmbracelet/crush) | 多模型 + MCP + LSP 增强，Go 写的 |

---

## 能力矩阵

| 维度 | Xenon | Aider | Claude Code | OpenCode | Crush |
| --- | :---: | :---: | :---: | :---: | :---: |
| **MCP 协议** | ✅ stdio + HTTP/SSE（含 `endpoint` 发现、按 JSON-RPC id 关联、断线重连；Streamable HTTP 未实现） | ❌ | ✅ 一等公民 | ✅ | ✅ stdio/http/sse |
| **作为 MCP server** | ✅ `xenon mcp-serve`：任务 + 四个核对工具（verify / evidence / blocking_reason / audit），只读 fail-closed | ❌ | ❌ | ❌ | ❌ |
| **多模型路由** | ✅ 12 家厂商 | ✅ ~10 | ❌ Claude only | ✅ 50+ | ✅ 18+ |
| **可验证执行** | ✅ **账本 + claim 绑定 + 失败即债务** | ❌ 只给 diff | ⚠️ 权限提示，无账本 | ❌ | ❌ |
| **多阶段配置** | ✅ 6 个 loop profile（同一个循环，参数不同；`react` 只是 `direct` 的别名） | ❌ | ❌ | ❌ | ⚠️ 可 mid-session 换 LLM |
| **本地优先** | ✅ Ollama + 本地凭据 | ⚠️ CLI 本地，模型云 | ❌ | ✅ | ✅ Ollama / llama.cpp |
| **工具断路器** | ✅ 3 失败熔断 | ❌ | ❌ | ❌ | ❌ |
| **上下文压缩** | ✅ 6 步 @ 80% | ❌ | ✅ | ❌ | ❌ |
| **空洞回答检测** | ❌ 已退役（v0.9.x）：改由回执与债务表达，不做阻断式结构校验 | ❌ | ❌ | ❌ | ❌ |
| **三阶段预算** | ⚠️ 有界预算时启用；默认 unlimited 时仅 EXPLORE | ❌ | ❌ | ❌ | ❌ |
| **开源协议** | ✅ MIT | ✅ Apache 2.0 | ❌ 闭源 | ✅ MIT | ✅ FSL-1.1-MIT |
| **实现语言** | Python 3.10+（交互界面 TypeScript / Ink） | Python | TypeScript | Go | Go |

---

## 各维度详解

### 1. MCP 协议

| 项目 | 能力 |
| --- | --- |
| **Xenon** | stdio 传输完整；HTTP/SSE 走完整握手（`endpoint` 发现 + 按 id 关联 + 重复事件去重 + 断线重连一次，失败即 `fail-closed`）；Streamable HTTP（2025-03-26）未实现；子进程用 `select` + 墙钟超时（v0.2.0 B11 修复），不会被 `readline` 无限阻塞；进程退出用 `terminate()` + 兜底 `kill()`，**无僵尸进程**。 |
| Aider | 不支持 MCP。用自定义 plugin 机制扩展工具。 |
| Claude Code | MCP 一等公民，原生支持；Anthropic 自家协议。 |
| OpenCode | 支持 MCP。 |
| Crush | 支持 MCP（stdio/http/sse 三种类型）；不支持自动重启 MCP server。 |

**Xenon 优势**：stdio 传输完整，且带 B11 修复的墙钟超时（v0.2.0 `bf6e83a` 修复），子进程挂死不会拖死整个 agent；HTTP/SSE 有完整握手与 id 关联（#427），但 Streamable HTTP 仍未实现。
**Xenon 劣势**：和 Claude Code 相比，MCP server **不自动重启**——子进程挂掉需要 `/mcp add` 重新添加。这是已知后续项（不是技术不能，是优先级让位给 #19 等 v0.3.0 重写）。
**方向相反的一侧**：Xenon 自己也能起成 MCP server（`xenon mcp-serve`），把
任务 + 四个核对工具（`verify` / `evidence` / `blocking_reason` / `audit`）交给其他 Agent 调用；
默认只读、失败关闭，见 [MCP_SERVER](../reference/MCP_SERVER.md)。

### 2. 多模型路由

| 项目 | 能力 |
| --- | --- |
| **Xenon** | 12 家厂商一处配置：`openai` / `anthropic` / `deepseek` / `ark` / `google` / `zhipu` / `qwen` / `moonshot` / `baichuan` / `minimax` / `xiaomi` / `ollama`（含本地模型）；`provider_priority` 角色级优先级；per-provider `httpx.Client` 长连接池复用（v0.2.0 R3 修复）。 |
| Aider | ~10 provider，OpenAI 兼容协议都可接入。 |
| Claude Code | 仅 Claude 系列模型（opus / sonnet / haiku）。 |
| OpenCode | 50+ provider，Catwalk 自动发现。 |
| Crush | 18+ 内置 provider，支持 OpenAI / Anthropic 兼容协议自接入。 |

**Xenon 优势**：和 Aider / Crush 同级（多 provider 接入），但有**断路器自动降级**——3 连续失败自动冷却，比 Crush 多了这个生产级特性。
**Xenon 劣势**：provider 数量不如 OpenCode（50+）和 Crush（18+），但 12 个覆盖了主流 + 本地。

### 3. 一个循环 + 多阶段配置（**核心差异化**）

| 项目 | 能力 |
| --- | --- |
| **Xenon** | **一个循环 + 6 个 profile**：`direct` / `plan-execute` / `reflection` / `plan-react` / `plan-reflection` / `react-reflection`。模式是**一张表里的参数**（要不要先计划、每步是否独立预算、收尾是否反思、反思几轮）。`react` 与 `direct` 的 profile 完全相同，因此只是别名——7 个引擎类已经删掉了。 |
| Aider | 单一 chat + 工具调用循环。 |
| Claude Code | 单一 agent loop（可切模式预设）。 |
| OpenCode | 单循环。 |
| Crush | "Flexible: switch LLMs mid-session preserving context" — 这是**换模型**（同一循环内），不是换阶段配置。 |

**Xenon 的定位（v0.9 起）**：差异化不是「模式最多」，而是**执行可验证**：

- 只追加的账本：每次工具调用留下带哈希链的回执，`xenon replay` 可离线复盘；
- claim → fact 绑定：模型说「我改了 a.py」必须绑定到真实回执，绑定不上就是债务；
- fail-closed：没有证据的收尾会被阻断，除非用户显式 `--accept-debt`（且**永不接受已证伪的结果**）；
- 同一套循环：策略、验证、交付不随模式分叉，行为可统一验证。

多阶段配置仍然保留，但它是**同一循环的参数化**，不再是 7 份复制的循环。旧版把同一套循环复制 7 次，导致工具语义散落在 prompt、plan 校验、TaskState、ClaimGate、delivery 五处——这是被删掉的原因，不是被隐藏的原因。

### 4. 本地优先

| 项目 | 能力 |
| --- | --- |
| **Xenon** | Ollama 本地模型；凭据存 `~/.xenon/credentials.yaml`，不联网；`~/.xenon/` 完整本地状态（compact / memory / sessions）。 |
| Aider | CLI 本地跑，模型走云端。 |
| Claude Code | 闭源 + 云端 only。 |
| OpenCode | 开源，Ollama 支持。 |
| Crush | 开源，Ollama / llama.cpp / LM Studio / LiteLLM / omlx 全支持。 |

**Xenon 优势**：和 Crush 同级（Ollama + 凭据本地 + 状态本地），但多模型 provider 数量约 Crush 的 2/3。
**Xenon 劣势**：本地运行时支持不如 Crush 细（Crush 支持 5 种本地运行时，Xenon 只支持 Ollama）。

### 5. 工具断路器

| 项目 | 能力 |
| --- | --- |
| **Xenon** | `CircuitBreaker` 每工具独立断路器，`failure_threshold=3`（默认 3 连续失败）→ `OPEN` 状态熔断，`cooldown=30s` 冷却（half_open 失败翻倍，max 600s）；每 ToolExecutor 实例独立注册表（同一循环内跨 run 累积断路状态，保证测试隔离）。 |
| 其它 4 项 | ❌ 都不做。 |

**Xenon 优势**：**这是全表独有的生产级特性**。其他 4 个项目在 tool 失败时只重试或不重试，**没有熔断 + 指数退避**机制。Xenon 在工具反复失败时会进入 OPEN 状态直接拒绝请求，保护 LLM token 不被空转消耗。

### 6. 上下文压缩

| 项目 | 能力 |
| --- | --- |
| **Xenon** | `Compactor` 6 步结构化压缩器，在 Token 窗口达 80% 触发；循环内每 5 轮自动压缩抑制 O(n²) 增长（v0.2.0 F4 修复）；持久化到 `~/.xenon/compact/`。 |
| Claude Code | ✅（实现细节未公开）。 |
| 其它 3 项 | ❌。 |

### 7. 空洞回答检测

| 项目 | 能力 |
| --- | --- |
| **Xenon** | `HollowDetector` 三类信号：①`len<5` 快速失败；②`tool>=5 && len<100` 不成比例；③15 个反模式正则 + 组合判定（命中正则 AND（长度不足 OR 结构差））。 |
| 其它 4 项 | ❌。 |

**Xenon 优势**：**全表独有**。空洞回答是 L1 结构层唯一阻断类校验（`turn/gate.py`）：命中后同回合反馈重试、同因熔断；语义类问题走 L2「待人工核验清单」不阻断。

### 8. 三阶段预算

| 项目 | 能力 |
| --- | --- |
| **Xenon** | `BudgetManager` 三阶段软预算只在显式设置有界步数时生效；默认 `XENON_MAX_ITERATIONS=0`（unlimited）时 ratio 恒为 0，阶段保持 EXPLORE，CONVERGE 不启用。奖励仅保留压缩奖励。三阶段的 token/time 化或移除见 #184。 |
| 其它 4 项 | ❌。 |

**Xenon 优势**：**全表独有**。这是 Xenon 区别于"调 LLM API 的 CLI 工具"的核心——不只是问 LLM 答啥，而是**有节律地引导 LLM 走向最终答案**。

---

## 怎么选

| 你的场景 | 推荐 |
| --- | --- |
| 我要快速 git commit 风格的代码编辑 | Aider（成熟、git 集成深） |
| 我只用 Claude 模型，要 MCP | Claude Code（官方、一等 MCP） |
| 我要 50+ provider，TUI 美观 | OpenCode |
| 我要 Go 写的快、轻、本地多运行时 | Crush |
| **我要「跑完能复盘、结论要有证据」+ 12 家厂商 + MCP** | **Xenon** |
| 我要研究 agent 循环的参数化（同一个 loop，7 组 profile） | **Xenon**（这是实验平台） |
| 我要做国产 / 中文 / 本地化 | **Xenon**（DeepSeek / Qwen / Ollama 三件套） |

---

## 已知后续项

- MCP server **不自动重启**（Xenon 唯一不补的 MCP 特性，#19 v0.3.0 路线）
- provider 数量（12）落后 OpenCode（50+）和 Crush（18+），但 12 个覆盖主流
- 本地运行时仅支持 Ollama，Crush 支持 5 种

提交 issue 之前可以先看 [CHANGELOG.md](../../CHANGELOG.md) 确认版本。
