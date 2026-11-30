# DeepSeek 缓存最佳实践指南

> 让每一次 API 调用都尽可能命中缓存。本文价格按 DeepSeek 中文官方文档于 **2026-07-21** 核对。

---

## 目录

1. [DeepSeek 缓存是什么？](#1-deepseek-缓存是什么)
2. [缓存命中条件](#2-缓存命中条件)
3. [提示词对齐策略](#3-提示词对齐策略)
4. [Xenon 三层监控体系](#4-xenon-三层监控体系)
5. [CacheTracker 编程接口](#5-cachetracker-编程接口)
6. [费用对比：省了多少？](#6-费用对比省了多少)
7. [命中率骤降诊断](#7-命中率骤降诊断)
8. [快速检查清单](#8-快速检查清单)

---

## 1. DeepSeek 缓存是什么？

DeepSeek API 实现了**自动上下文缓存**（Context Caching）。当你重复发送相同的 prompt 前缀时，DeepSeek 服务端会自动复用之前的计算结果，只对新增内容进行计算。

### 定价差异

| 模型 | 缓存命中（¥/百万） | 缓存未命中（¥/百万） | 输出（¥/百万） | hit/miss 价差 |
|------|--------------------:|----------------------:|----------------:|--------------:|
| `deepseek-v4-flash` | 0.02 | 1 | 2 | 50 倍 |
| `deepseek-v4-pro` | 0.025 | 3 | 6 | 120 倍 |

> 以 V4 Pro 的 1000 token 输入为例，命中缓存约 ¥0.000025，未命中约 ¥0.003——相差 120 倍。价格可能调整，以[官方价格页](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)为准。

当前正式模型为 `deepseek-v4-pro` 和 `deepseek-v4-flash`，均支持思考/非思考模式、工具调用、1M 上下文与最大 384K 输出。旧别名 `deepseek-chat` / `deepseek-reasoner` 将于北京时间 2026-07-24 23:59 停用，Xenon 不再把它们作为离线兜底模型。

DeepSeek V4 思考模式的工具续轮必须原样带回 `reasoning_content`、assistant `tool_calls` 和与之匹配的 `tool_call_id` 结果，Xenon 会自动保留这条协议链。思考模式不支持强制 `tool_choice`；当调用者显式使用 `required`、`none` 或指定函数时，Xenon 仅对该次请求自动设置 `thinking.type=disabled`，以保持 `tool_choice` 语义。

`deepseek-v4-pro` 注册时默认使用 `reasoning_effort=max`。该配置会写入
`models.yaml`，并透传到普通、流式和原生工具调用请求；需要降低延迟时可执行：

```text
❯ /set_model ds-pro deepseek/deepseek-v4-pro reasoning_effort=high
```

### 对开发者的影响

如果你在开发 AI 应用（Agent、Chatbot、代码助手），system prompt 和工具定义通常占据 2000-5000 token，且**每次调用都完全相同**。只要 prompt 结构对齐，这些固定部分就能持续命中缓存，带来巨大的成本节省。

---

## 2. 缓存命中条件

DeepSeek 的缓存判定基于 **prompt 前缀匹配**：

```
请求 1: [system_prompt] [tool_defs] [user_msg_A]
请求 2: [system_prompt] [tool_defs] [user_msg_B]
                                    ↑ 从这里开始不同
                                    ↑ system_prompt + tool_defs 命中缓存
```

### 会破坏缓存的情况

```
请求 1: [system_prompt] [current_time: 2026-07-20 09:00] [user_msg]
请求 2: [system_prompt] [current_time: 2026-07-20 09:01] [user_msg]
                         ↑ 时间变了！整个前缀失效
```

**任何前缀中的变化都会导致该位置之后的所有 token 缓存失效。**

---

## 3. 提示词对齐策略

### 核心原则：固定内容前置，动态内容后置

```
✅ 正确结构：
┌─────────────────────────┐
│ system_prompt（固定）     │  ← 固定前缀
│ project_context（会话稳定）│  ← 项目内保持稳定
│ conversation_history     │  ← 已发生的完整对话
├─────────────────────────┤
│ working_memory（易变）    │  ← 动态内容靠近尾部
│ retrieved_memory（易变）  │
│ current_user_message     │  ← 当前请求始终最后
└─────────────────────────┘

❌ 错误结构：
┌─────────────────────────┐
│ context: {current_time}  │  ← 时间变了！
│ system_prompt（固定）     │  ← 虽然固定，但前面的时间已破坏缓存
│ user_message             │
└─────────────────────────┘
```

### Xenon 自动分层

Xenon 在 `ContextManager` 和各推理引擎中统一使用缓存层级：

- 稳定层：引擎指令、会话内固定的项目上下文
- 历史层：已经完成的用户/助手/工具对话，顺序不变
- 请求信封：工作记忆、按当前问题检索出的长期记忆、本轮执行边界和用户请求；首次发送后作为不可变历史保存
- 模型轨道：按模型、引擎、阶段、工具契约和 context epoch 分轨，模型切走再返回时继续追加全局会话后缀

**内核单轮请求的实际字节顺序**（`xenon/kernel/view/base.py` +
`xenon/harness/llm.py`）：

```
system   人格 / workspace / 常驻工具目录 / 项目规则与技能索引        ← 整个会话不变
tools    常驻工具 + 会话级 MCP 契约（只追加、schema 定稿）          ← 整个会话不变
user     task brief：Mode / 执行边界 / 目标 / 约束 / 检索上下文 / 布局  ← 整个任务不变
         Earlier turns 投影                                        ← 整个任务不变
         阶段协议（planner / actor / finisher …）                  ← 每种阶段不变
         最新事件 + 本轮指令                                        ← 每次调用才变
```

关键规则：**任务级文本（目标、约束、边界、检索记忆、工作区布局、本任务
选中的 MCP 工具名）不能放进 system**。厂商按 system → tools → messages
序列化，system 里改一个字节，后面的工具块就整块重新计费。这些文本放在
turn 的 task brief 里：同一个任务内仍然整段命中缓存，而新任务的第一调用
只损失 brief 之后的部分。

工具块本身也必须是**会话稳定**的：`SessionToolContract`（`xenon/repl/
session_tools.py`）把每个任务的 MCP 选择累加成一个只追加的并集（首次
出现顺序，上限默认 32，淘汰最久未被选择且不是本任务刚选中的），一个工具
在本会话第一次执行后保持展开 schema，不再在下一个任务退回索引行。此前
每个任务重新选一次、schema 每个任务重置一次，新任务第一调用只能命中
system + 工具块的前约 1.6k token。

契约**只在有证据时增长**：`select_mcp_tool_specs(..., relevant_only=True)`
要求目标里真的出现工具名（或名称词干），一个偶然共享的描述词（分值 2）不算；
没有证据时返回空集，而不是用目录顺序填满预算。实测：一个只执行
`print(11*12)` 的任务曾因此把 8 个无关 GitHub 工具永久追加进会话契约，导致
后续每个任务的工具块都被重写。逐任务 prompt 仍保留目录补位（它是每次重建
的），只有会话契约是"无证据不增长"。

**证据只用用户原话**：第二轮起，前端的 `objective` 是冻结请求信封（常驻
上下文 + 学到的教训 + 本轮请求）。信封里
`{"session_created_files": …}` 这类记账键不是用户词汇，曾让 13 个 GitHub
PR 工具过阈值，工具块 2581 → 3228。`RuntimeAdapter.mcp_extra_specs()` 因此
用 `user_objective` 打分；信封仍是模型读到的内容，但不是任务需求的证据。

turn 内的顺序按**生命周期**排，不按阅读顺序：任务稳定的 brief / earlier
在最前，阶段稳定的协议其次，只有事件是每次调用新增的。earlier 投影放在
协议之前，finisher 就能复用 planner 已经付过费的字节。

每次 `model_usage` 账本事件带 `model` / `phase` / `system_tokens` /
`tools_tokens` / `cacheable_tokens` / `turn_tokens` / 真实 hit/miss。
DeepSeek 只回 `prompt_cache_hit_tokens`，miss 由 `prompt − hit` 推出——
否则账本里的 miss 恒为 0，看不到真实成本。

**看成本，不看命中率。** 命中 token 仍然计价（flash ¥0.02/M vs 未命中
¥1/M），所以把历史垫进前缀可以把命中率做到 99%，账单反而更高。一个 13k
的请求、2.5k 新字节，命中 10.5k 时成本约 ¥0.0029；垫到 100k、命中 97.5k
时约 ¥0.0045。命中率只在同一个 prompt 规模下可比；跨设计比较请看
「每任务 miss token」。当前剩余 miss 主要是任务 brief（目标/约束/检索记忆/
布局）和 finisher 的工作集，它们本来就是这一次任务的新信息。

单轮回答指导不会再作为 system overlay 插入历史前方。优化后的 Prompt 会以无边框、低亮度辅助文本显示；`/cost` 和固定底栏展示的是 DeepSeek API 返回的真实命中数据，而不是客户端预测值。

### 多模型切换真实验收

2026-07-27 使用 DeepSeek API 对 Cache Rails 进行了 10 次交替调用验收：

| 指标 | 结果 |
|------|------|
| 调用顺序 | Flash / Pro 交替，各 5 次 |
| 活跃轨道 | 2 条，每个模型 1 条 |
| 轨道分叉 | 0 |
| 返回原轨道后的真实命中 | 连续两轮合计 16/16 次 |
| 每轮 8 次热调用 input token 命中率 | 96.57% / 96.74% |

该结果验证的是“模型切走后保留自己的前缀，再次路由回来继续追加”，而不是把所有
模型强行塞入同一条历史。测试使用厂商 usage 中的 hit/miss token 作为证据；首次
进入每个模型仍是预期的冷启动。可通过 opt-in 测试
`tests/test_cache_rails_live.py` 复验，实时结果会受厂商缓存状态影响。

---

## 4. Xenon 四层缓存闭环

Xenon 提供四层缓存可见性与安全调优，全部基于本地确定性计算，**不额外消耗 LLM API**：

### L1：底部 Toolbar（实时）

```
  ● deepseek  ·  … · deepseek/deepseek-v4-pro  ·  direct  ·  context 3.1%  ·  cache 99%  ·  <¥0.01  ·  00:38  ·  Ctrl+O details  ·  Shift+Tab mode
```

| 指标 | 说明 |
|------|------|
| `context 3.1%` | 当前上下文窗口使用率 |
| `cache 99%` | 当前进程累计的 DeepSeek 缓存命中率；只有真实稳定前缀/历史/上下文变化才显示 `cache cold` |
| `<¥0.01` | 累计预估人民币费用 |

TS 前端把它固定在底栏并在每轮结束后刷新；内置编辑器（`xenon --ui python`）在每轮开始前打印同一组字段。终端较窄时会按优先级省略次要字段。

### L2：`/cache` 请求级证据与诊断

```text
❯ /cache status
缓存状态: WARM
  实际命中率: 99.3% · 字段覆盖率: 100%

❯ /cache explain
最近一次缓存判定: WARM
  直接证据: API 返回 hit=3,072, miss=23

❯ /cache doctor
Cache Doctor
  ✅ 缓存字段: 厂商在 3/3 次响应中返回缓存字段

❯ /cache lanes
Cache Rails · 模型提示词轨道
  ● deepseek/deepseek-v4-pro · react/reason_act · 请求 4 · 约 12,480 tokens
```

`status` 看当前状态，`explain` 区分厂商直接证据与本地 Manifest 推断，
`history` 查看不含 Prompt 原文的跨会话记录，`lanes` 查看各模型的活跃追加式
轨道、事件游标和可复用 Token，`doctor` 检查缓存族抖动、轨道分叉、动态 system
内容和前缀效率。没有缓存字段时显示 `N/A`，不会伪装成 `0%`。

`/cache optimize --dry-run` 只输出建议；`--apply` 启用保守的缓存亲和路由，
`--disable` 可恢复。亲和只在同能力 tier、健康且基础分接近的模型之间打破
平局，不越过显式 `-m`、会话锁、能力或健康排序，也不会发送预热请求。

### L3：`/cost` 命令（完整面板）

```
╭── /cost ─────────────────────────────────────╮
│ 模型: deepseek-v4-pro                         │
│   调用次数: 2                                  │
│   Input: 6,747 tokens  Output: 718 tokens     │
│   缓存命中: 3,712 (55.0%)                      │
│   缓存未命中: 3,035 (45.0%)                    │
│   预估费用: ¥0.0135                            │
│   节省: ¥0.0110 (44%) vs 全未命中              │
╰───────────────────────────────────────────────╯
```

在对话中随时输入 `/cost` 查看详细的按模型 breakdown。

### L4：退出省钱报告（自动）

```
╭── 📊 本次会话省钱报告 ─────────────────────────╮
│ deepseek-v4-pro  2 次 · 7,465t · 💾55% · ¥0.0135 │
│                                                  │
│ 合计  7,465 tokens · 💾55% · ¥0.0135 · 💡省 ¥0.0110 (44%) │
╰──────────────────────────────────────────────────╯
再见！
```

`/exit` 或 `Ctrl+C` 两次退出时自动打印整次会话的总账单。

---

## 5. CacheTracker 编程接口

如果你在代码中使用 Xenon 的 LLM 客户端，可以通过 `CacheTracker` 编程式获取缓存数据：

```python
from xenon.utils.deepseek_cache import CacheTracker
from xenon.utils.llm_client import register_response_callback, chat_completion

# 创建 tracker（自动注册为全局回调）
tracker = CacheTracker()

# 正常调用 LLM——tracker 自动记录
response = chat_completion(
    "deepseek/deepseek-v4-pro",
    messages=[{"role": "user", "content": "你好"}],
    max_tokens=100,
    reasoning_effort="max",
)

# 实时查询
print(tracker.cache_hit_rate)        # 0.96 → 96%
print(tracker.estimated_cost_yuan)   # 0.0135
print(tracker.savings_pct)           # 44

# 按模型查看
for model_id in tracker.all_models:
    snap = tracker.model_snapshot(model_id)
    print(f"{model_id}: {snap['cache_hit_rate']:.1%}")

# 清理
tracker.close()
```

### 命中率骤降检测

```python
alert = tracker.check_hit_rate_drop()
if alert:
    print(f"⚠️ 命中率骤降: {alert['recent_rate']:.0%} "
          f"(vs 历史 {alert['older_rate']:.0%}，下降 {alert['drop_pct']:.0%})")
    # 可能原因：system prompt 变更、提示词结构变化
    print(f"建议: {alert['suggestion']}")
```

- 滚动窗口对比（最近 N 次 vs 前 N 次）
- 阈值：下降超过 40% 触发告警
- 自动生成修复建议（如检查 system prompt hash 是否变化）

---

## 6. 费用对比：省了多少？

以下仅以 V4 Pro 官方单价举例。假设每次对话的 system prompt + 工具定义约 **3000 token**，用户消息约 **200 token**，模型输出约 **500 token**，每天 **50 次调用**。

### 未优化（命中率 0%）

| 项目 | 计算 | 费用/天 |
|------|------|---------|
| Input miss | 3000 × 50 = 150K token × ¥3.0/1M | ¥0.45 |
| Output | 500 × 50 = 25K token × ¥6.0/1M | ¥0.15 |
| **合计/天** | | **¥0.60** |

### 优化后（命中率 94%）

| 项目 | 计算 | 费用/天 |
|------|------|---------|
| Input hit | 3000 × 50 × 0.94 = 141K token × ¥0.025/1M | ¥0.0035 |
| Input miss | 3000 × 50 × 0.06 + 200 × 50 = 19K token × ¥3.0/1M | ¥0.057 |
| Output | 25K token × ¥6.0/1M | ¥0.15 |
| **合计/天** | | **¥0.21** |

> 每天节省 ¥0.39，**月度节省 ¥11.7，年度节省 ¥142**。如果你有 10 个用户、100 个用户，节省量线性放大。

### 更大规模场景

| 日调用量 | 未优化费用/月 | 优化后费用/月 | 月节省 |
|----------|-------------|-------------|--------|
| 50 | ¥18 | ¥6.3 | ¥11.7 |
| 500 | ¥180 | ¥63 | ¥117 |
| 5,000 | ¥1,800 | ¥630 | **¥1,170** |
| 50,000 | ¥18,000 | ¥6,300 | **¥11,700** |

---

## 7. 命中率骤降诊断

如果你发现缓存命中率突然下降，按以下步骤排查：

### Step 1：先确认数据是不是“未知”

运行 `/cache status`。`N/A` 表示厂商没有返回缓存字段，不能据此判断为零命中；
`COLD` 表示还没有足够样本。

### Step 2：查看最近请求的直接证据

运行 `/cache explain`，核对模型、引擎、阶段、真实 hit/miss token，以及本地
Manifest 推断出的模型切换、工具契约变化、上下文压缩代次或稳定前缀变化。

### Step 3：运行确定性检查

运行 `/cache doctor`。Prompt Compiler 会报告固定 system 区中的日期/时间等动态
内容，但不会静默改写用户指令；工具 schema 与 response format 会确定性排序。

### Step 4：预览安全优化

运行 `/cache optimize --dry-run`。确认边界后可使用 `--apply`；如不希望路由使用
缓存亲和，随时执行 `/cache optimize --disable`。这两个操作都不会调用模型。

V4 默认启用思考模式。模型发起工具调用后，下一次请求必须带回该 assistant 消息的 `reasoning_content`、`tool_calls` 以及匹配 `tool_call_id` 的工具结果。Xenon v0.7.0 起在 ReAct 原生工具链和当前会话的后续轮次中保留这组协议消息，避免工具调用后丢失思考状态。

---

## 8. 快速检查清单

在 Xenon 中，你只需要记住：

- [ ] **看固定底栏** — `cache` 后面的数字是当前进程累计命中率；新模型/新 phase 不会自动显示 cold
- [ ] **看到 cold / n/a？** — 底栏 `cold` 只表示稳定前缀/历史/上下文变化；`n/a` 表示还没有样本或无缓存字段
- [ ] **命中异常？** — 输入 `/cache doctor` 查看缓存族、前缀和工具契约诊断
- [ ] **想安全调优？** — 先运行 `/cache optimize --dry-run`，确认后再 `--apply`
- [ ] **退出时看一眼** — `/exit` 会打印本次会话总共省了多少钱
- [ ] **需要压缩上下文？** — `/compact` 会开启新的缓存代次，先接受下一次可能 cold

---

## 延伸阅读

- [DeepSeek 模型与价格](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)
- [DeepSeek 思考模式](https://api-docs.deepseek.com/zh-cn/guides/thinking_mode)
- [Xenon CacheTracker 源码](../../xenon/utils/deepseek_cache.py)
- [Xenon Prompt Compiler 源码](../../xenon/utils/prompt_compiler.py)
- [Xenon `/cost` 命令实现](../../xenon/repl/commands.py)
- [Xenon 视觉桥接器源码](../../xenon/tools/vision_bridge.py) — 让 DeepSeek 通过模型池"看见"图片

---

*最后更新：2026-07-27 · Xenon v0.7.3*
