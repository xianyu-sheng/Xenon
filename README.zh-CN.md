# Xenon

[![CI](https://github.com/xianyu-sheng/Xenon/actions/workflows/ci.yml/badge.svg)](https://github.com/xianyu-sheng/Xenon/actions/workflows/ci.yml)
[![codecov](https://codecov.io/gh/xianyu-sheng/Xenon/branch/main/graph/badge.svg)](https://codecov.io/gh/xianyu-sheng/Xenon)
[![Release](https://img.shields.io/github/v/release/xianyu-sheng/Xenon)](https://github.com/xianyu-sheng/Xenon/releases)
[![GitHub stars](https://img.shields.io/github/stars/xianyu-sheng/Xenon?logo=github)](https://github.com/xianyu-sheng/Xenon/stargazers)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)

<p align="center">
  <img src="docs/logo-animated.gif" alt="Xenon — 像素跑者沿中线奔跑，逐渐消散重组为方块 XENON 标识" width="440">
</p>

<h3 align="center">Agent 说改好了。Xenon 帮你核对。</h3>

**Xenon 是 AI 编程 Agent 的独立验证层。** 它对照 Git 核查 Agent 声称的改动，指出还需要人工复核的部分。用 **Audit** 事后核查会话，或通过 **MCP** 在 Agent 回答前核查改动。
支持 Claude Code、Codex、DeepSeek Harness、Pi、OpenHands 和 SWE-agent。

**试一次离线审计**　需要 Python 3.10+ 和 Git，无需 API Key 或自己的会话日志。

```bash
python -m pip install --upgrade xenon-harness==1.2.1
xenon demo
```

合成日志声称改动了三个文件。临时仓库里有 `calc.py` 和 `test_calc.py` 的变化，缺少 `CHANGELOG.md` 的改动。
日志提到了 `pytest -q`，但没有独立执行证据。运行 `xenon demo --json` 查看结构化报告。

**验证范围**　Audit 和默认 MCP 核验对照文件路径。[可选检查点](docs/evidence/codex-checkpoints/)还可跟踪指定文字或 [Python 符号](docs/evidence/pi-checkpoints/)的变化。这些检查不调用模型，也不能单独证明行为正确。

**原来的问题解决了吗？** 在[可复跑的运费示例](docs/evidence/regression-replay/README.md)里，两个候选都通过了自己的测试。原断言要求运费为 8。改对实现的版本返回 8，只放宽断言的版本仍返回 0。加上 `--compare` 可独立复核这个场景。

上方演示使用已发布的 1.2.1。在 `main` 源码根目录新建并激活虚拟环境后，可用当前代码复核运费示例。

```bash
python -m pip install -e ".[dev]"
python -X utf8 -I docs/evidence/regression-replay/run.py --compare
```

**在 GitHub 上试用 Xenon Review**　向本仓库提交 PR 时，在描述的 `xenon-paths` 区块中每行填写一个预计修改的路径。直接推送到 `main` 时，Review 逐条读取第一父链上的提交说明。未声明时只列出变动，[检查亮绿灯也可能代表未核验](https://github.com/xianyu-sheng/Xenon/actions/runs/51966293074/job/160670686560)。

[真实核验记录 · 6 个路径匹配](https://github.com/xianyu-sheng/Xenon/actions/runs/50469876464) · [声明示例与本地复核](docs/evidence/pr-audit/) · [反馈与误判报告](https://github.com/xianyu-sheng/Xenon/issues/540)

**看一次五步编辑。** 要求保留 `add` 并新增 `multiply` 和 `double`。第 3 步哪段代码消失了？第 5 步补回来了吗？Xenon 把调用方报告的角色和实测文字变化分别列出。

![从任务开始到交付，Xenon 记录 multiply 消失和恢复的过程](docs/evidence/codex-checkpoints/demo.zh-CN.gif)

**[v1.2.1 更新说明](https://github.com/xianyu-sheng/Xenon/releases/tag/v1.2.1)**　欢迎界面仅在启动时显示，终端和仪表盘优先展示回答与证据。账本续写会核对历史，路径审计保留大小写、前导点和目录。

> **Research beta · v1.2.1**　[九个离线控制用例](docs/evidence/false-completion/)使用模拟工具回执。当前内核尚未重跑 SWE-bench，请勿用于生产环境。

<p align="center">
  <a href="#审计其他-agent">审计</a> ·
  <a href="#作为-mcp-server">MCP server</a> ·
  <a href="#安全机制">安全机制</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="#内核架构">内核架构</a> ·
  <a href="#证据与失败语义">证据</a> ·
  <a href="#评测">评测</a> ·
  <a href="docs/README.md">文档</a> ·
  <a href="#社区资源">社区资源</a> ·
  <a href="https://github.com/xianyu-sheng/Xenon/issues">Issues</a> ·
  <a href="README.md">English</a>
</p>

> [!TIP]
> **The model proposes; the harness proves.** Xenon 不把 LLM 当裁判，也不让多个同构引擎各自解释工具。它只保留一个 `LoopRuntime`：模型输出 capability action，catalog 绑定工具，gateway 返回 receipt，controller 决定 repair/debt，`Finalizer` 独占交付提交。

## 审计其他 Agent

同一套「claim vs receipt」的拆分，也能用在别人的会话上。把 Xenon 指向 Claude Code、Codex、DeepSeek Harness、Pi、OpenHands 或 SWE-agent 的日志，它会把**日志声称的**与**工作区实际显示的**分开：

```
$ xenon audit-external ~/.dsh/sessions/<ws>/<id>/session.v4.jsonl.zstd --workspace ~/repo
**❌ 声明与工作区冲突**
**日志声明：** 改动 3 个文件 · 命令 1 条；声明只是声明，不是证据。
**工作区实测：** 相对基线变动 2 个文件
## 与工作区冲突（1）
- `CHANGELOG.md` — 日志声称改过，工作区没有对应改动
```

接一个新 agent 只是写一个 `xenon/adapters/` 里的 adapter——一个记录读取器 + 一张工具语义表，不是一条新流水线；今天已内置六个（Claude Code、Codex、DeepSeek Harness、Pi、OpenHands、SWE-agent），契约由跑遍每个 adapter 的测试钉住。要往哪走、以及刻意不做什么，见 [DIRECTION](docs/DIRECTION.md)。

一条真实的 OpenHands 会话已被端到端审计，并带一键复现：[docs/evidence/openhands-audit](docs/evidence/openhands-audit/)——原始轨迹、模型 patch、以及一个重跑审计并断言结论的脚本。不调模型、不要 key，谁跑结果都一样。

## 作为 MCP server

[看两个 Pi 角色修改同一个 Python 函数](docs/evidence/pi-checkpoints/)。[可选扩展](integrations/pi/xenon-checkpoints/)在工具执行前后自动采样。为 MCP 指定 `--ledger-dir`，重启后即可按 ID 续接和回放。
从仓库根目录运行 `xenon replay docs/evidence/pi-checkpoints/session.jsonl` 查看新增、删除和恢复记录。[Codex 与 Claude Code 实验性钩子](integrations/hooks/)

Xenon 可以把「跑任务 + 读证据 + 审计别人的记录」暴露给其他 Agent：

```bash
xenon mcp-serve --workspace /path/to/repo --permission read-only
```

```bash
# 接入 Claude Code（本地配置）
claude mcp add xenon -- xenon mcp-serve --workspace /path/to/repo --permission read-only
```

**DeepSeek Harness**：从插件市场装——Plugins → 打开 **Custom plugin indexes**，
Discover → **Add index source** →
`https://raw.githubusercontent.com/xianyu-sheng/Xenon/main/integrations/dsh-market/index.json`，
搜 `xenon` → **Install**。手动加一行的备选见 [AGENT_HARNESSES](docs/reference/AGENT_HARNESSES.md)。

五个工具：一个跑任务，四个回答「算不算数」。

| 工具 | 作用 |
|---|---|
| `xenon_run_task` | 在工作区跑一轮内核任务，返回账本指针与证据标签 |
| `xenon_verify` | 事中：我改了这几个文件——算数吗？（逐条 `matched` / `contradicted` / `out_of_scope`，外加改了却没声称的） |
| `xenon_evidence` | 读一份账本，给出 phase / 证据 / claim↔receipt / 实际调用 |
| `xenon_blocking_reason` | 这一轮为什么没交付、下一步做什么（最多 5 条决定性事实） |
| `xenon_audit` | 审计另一个 Agent 的 transcript，区分「冲突」与「无法核验」 |

默认 **read-only 且 fail-closed**：没有交互式审批通道时，需要授权的调用直接失败并说明原因，不会挂起。
完整的安装、注册、权限、排错手册见 [MCP_SERVER](docs/reference/MCP_SERVER.md)；
Claude Code 的真实握手记录见 [docs/evidence/mcp-claude-integration](docs/evidence/mcp-claude-integration/)。

## 安全机制

Xenon 把「提议」和「裁决」分开：模型可以提议任意 action，确定性的 policy 决定它能不能执行，独立的 finalizer 决定它能不能变成永久交付。每一个 action 都要回答两个问题。

### 防止未授权动作

- **模型提案，harness 裁决。** `Strategy.propose` 只输出 capability action，只有 `Policy.check`（确定性 veto / approval，全程无 LLM）才能把它们送进 `ToolGateway`——副作用唯一的入口。
- **结构性安全规则绝不让步。** 工作区之外的写入、只读模式下的写入、以及能力/副作用不匹配（非网络能力带网络副作用、无 scope 授权的删除）**不经询问直接拒绝**——任何授权都不能覆盖。
- **`git push` 与破坏性命令需要人类裁决。** 它们从不会被静默放行：每次都需要明确审批，没有审批通道时 fail-closed 拒绝（例如 MCP server）。
- **超出默认策略的动作都需要审批**，默认是**一次性授权**——用一次即撤销、且严格限定在当次调用——不存在「永久允许一切」。
- **用户的约束是契约，不是提示。** 「不要修改 X」从轮次文本一路传到写入范围再传到工具边界：相对的「其他文件」不会悄悄扩大成全局禁令，被禁止的路径也不会被误写。见 [CLAUDE.md](CLAUDE.md) 的写入范围契约。
- **凭证静态加密**（Windows DPAPI，可选 keyring）；MCP server **fail-closed**：没有交互式审批通道时，需要审批的调用会带着原因失败，而不是挂起。

### 防止不可逆动作

- **只有 `Finalizer` 能提交。** preflight 审计不过就回滚这次 commit，而不是返回一段声称成功的文字。
- **有副作用的调用绝不重放。** 崩溃恢复精确到调用：`tool_started` 无回执 → 标记「结果未知」并开 debt，重启不会悄悄重复一次破坏性动作。
- **验证不了的工作挡在交付前。** claim 必须绑到 ledger receipt（V0 退出码 / no-op 写入 / commit sha → V1 步骤闭合 → V2 全局 obligation 覆盖）；无法确定性验证的语义要求是 `abstained`，绝不包装成 pass。
- **债务与弃权都显式化。** 缺口写成 debt，挡在交付前，直到出现 fact 或用户明确接受；哈希链证明过程未被篡改。

以上机制在 [`docs/evidence/component-matrix`](docs/evidence/component-matrix/)（九个真实任务场景，**54/54** 断言）里端到端跑过，并在 [`docs/reference/EXTERNAL_AUDIT.md`](docs/reference/EXTERNAL_AUDIT.md) 做过外部审计。

## 它和 Claude Code 有什么不同

能力面上两者接近：终端里跑、多轮、工具调用、MCP、计划模式、审批。如果你要的是一个**已经很好用的编码代理**，先用 Claude Code。

Xenon 想解决的是另一件事——**它凭什么说「做完了」**：

- **交付有物理边界**：只有 `Finalizer` 能提交；preflight 审计不过就回滚本次 commit，而不是返回一段“已完成”的文字。
- **claim 必须绑到 fact**：模型说「已创建 3 个文件」，这三个路径必须出现在 ledger 的 receipt 里，否则算 debt，挡住交付。
- **验证不了就 abstain**：语义类要求无法确定性验证时如实说「无法验证」，不包装成 pass。
- **每一步可回放**：一条 append-only ledger，`/evidence` 看到的是同一份真相，不是模型的自述。
- **能拦住的硬规则**：工作区之外的写入、只读模式下的写入、能力/副作用不匹配**不经询问直接拒绝**；`git push` 与破坏性命令需要明确的人类审批（无人能回答时 fail-closed 拒绝）；其余越权走一次性授权，用完即撤销。

一句话：**Claude Code 让你更快地完成工作；Xenon 试图让「完成」这件事可以被检查。**

## 内核架构

```text
                    ┌──────────── LoopRuntime（唯一 writer）────────────┐
 TaskSpec ─────────▶│ intake → running → tool_call → reconciling      │
                    │        → auditing → delivering → finalized      │
                    │ view      = Projection(ledger, catalog, spec)   │
                    │ action    = Strategy.propose(view)               │
                    │ decision  = Policy.check(action)                 │
                    │ receipt   = Gateway.execute(action)              │
                    │ verdict   = Controller.reconcile(...)            │
                    │ event     = Ledger.append(...)                   │
                    └─────────────────────────────────────────────────┘
          ▲                       │                        │
     Projections              ToolCatalog               EventSink
  ModelView / TaskState     core + MCP pack          TUI / JSONL / SDK
  PlanView / EvidenceView
```

### 七条不变量

- **I1 单 writer**：只有 `LoopRuntime` 能 append ledger。
- **I2 单入口**：所有工具副作用经过 `ToolGateway`；交付提交由 `Finalizer` 独占。
- **I3 单事实源**：ledger 是唯一真相；其他都是带 `input_seq` 的只读投影。
- **I4 语义接口**：kernel 只认 capability / obligation / receipt；工具名只活在 catalog。
- **I5 提案/事实分离**：LLM 输出是 `claim-*` / `hyp-*`；只有 binder 能产生 `fact-*`。
- **I6 单一决策权**：`VerificationController` 决定 repair / replan / abstain / abort。
- **I7 可回放**：同一 ledger 前缀产生逐字节一致的投影，回放过程零网络。

## 一个回合怎么走

```text
输入
  → TaskSpec：objective / user_objective / obligations / budget / permission
  → 模型提案：think / call_tool / submit_plan / update_plan / finish / abort
  → Catalog：capability → ToolSpec → ToolCall
  → Policy：allow / veto / require_approval
  → Gateway：七阶段 ToolExecutor → typed ToolReceipt
  → Controller：V0 receipt 不变量 / V1 step 后置条件 / V2 coverage
      bound         → 继续
      unresolved    → debt / repair / replan
      ambiguous     → abstain，不猜
      abstained     → 询问用户或保留 debt
  → Finalizer：preflight audit → intent → commit → receipt → final decision
      non-deliver   → 回滚本次 commit
  → Projection：/evidence /goal /resume /plan 读取同一 ledger
```

## 工具与 MCP

- `ToolCatalog` 用 **8 类 capability** 表达工具语义：`read / search / discover / edit / verify / vcs / shell / remote`；
- `discover`（`find_tools`）在调用前按意图查询目录，返回有界候选，所有权限模式下免费；
- 工具名只在 catalog/spec 出现，kernel 不分支具体工具名；
- MCP 使用 **per-tool ToolSpec**，不是把所有工具都塞给模型；
- 工具预算按 objective 做确定性选择（例如 46 个 GitHub 工具只注入 16 个），未知工具 `unresolved`；
- approval 是外部 MCP 调用的边界；每次授权绑定目标并带 TTL，调用后立即撤销；
- `git push` 在工具层需要明确的人类审批（无审批通道时 fail-closed 拒绝）；交付层的 push 仅在显式 `TaskSpec.allow_push=True` 时被允许（默认 False，直接拒绝交付）。

## 证据与失败语义

| 层级 | 检查 | 权威 |
|---|---|---|
| **V0** | exit code、no-op write、target 匹配、真实 test target、commit sha、worktree delta | controller |
| **V1** | step 的 `expects` 是否被 fact 关闭 | controller |
| **V2** | 全局 obligation coverage、负事实、semantic gap | deterministic binder + user abstention |

- 工具失败不会被关键词猜成成功；
- 零匹配是 `unresolved`，多匹配是 `ambiguous`，两者都不会静默取一个；
- 无法确定性验证的语义要求是 `abstained`，不是 pass；
- debt 会阻止交付，直到有 fact 或用户明确接受；
- 哈希链能证明过程未被篡改，但不证明模型结论正确。

```text
/evidence   查看当前 kernel ledger、V2 coverage、claims、debt 与链核验
/goal       查看目标/阶段/计划/未结债务
/resume     只恢复 ledger pointer，不重放已执行副作用
```

## 快速开始

需要 **Python 3.10–3.12** 与 **Node.js 20+**（交互界面是 TypeScript 前端；wheel 已内置构建产物）。

```bash
# 从 PyPI 安装（wheel 自带界面，无需 npm）
pip install xenon-harness

xenon --version   # 1.2.1
xenon             # 首次运行：若未配置凭证，界面会提示输入 /setup
```

> 国内镜像（清华、阿里等）同步 PyPI 有延迟，若提示 `No matching distribution found`，用 GitHub Releases 的 wheel 直装即可（不依赖镜像）：
>
> ```bash
> pip install https://github.com/xianyu-sheng/Xenon/releases/download/v1.2.1/xenon_harness-1.2.1-py3-none-any.whl
> ```

Windows 若提示 `'xenon' 不是内部或外部命令`，把 pip 输出的 Scripts 路径加入 `PATH`，或直接使用 `python -m xenon`。

```bash
# 源码安装
git clone --depth 1 https://github.com/xianyu-sheng/Xenon.git
cd Xenon && python -m venv .venv
.venv/Scripts/python -m pip install -e .        # Windows
source .venv/bin/activate && pip install -e .   # Linux / macOS

# 构建交互前端（源码检出没有构建产物；wheel 安装可跳过）
cd frontend && npm ci && npm run build:release && cd ..
```

首次启动后：`/setup` 选厂商、填 Key（掩码输入、静态加密保存）、选模型与模式。

### 在交互会话中读取公开网页

试试 `读取 https://example.com` 或 `总结 https://example.com`。请在审批时核对目标网址。直接读取只发起一次匿名 GET，展示原文摘录和来源。要求总结时，Xenon 会把摘录发送给你配置的模型，这次调用不提供工具。读取成功只能证明网站返回了这些内容，网页和总结的准确性仍需核实。

请一次只提供一个公开 HTTPS 链接，不要包含凭据或签名参数。网址和摘录会写入本地账本。这个快捷入口支持未压缩的 UTF-8 HTML、纯文本、Markdown、CSV 和 JSON，响应上限为 512 KiB，最多摘录 3,800 个字符。不会跟随重定向，也不执行页面脚本。如配置了 HTTPS 代理，代理负责其自身的 DNS 解析和访问限制。

查询当天天气可以输入 `今天重庆天气怎么样`。当问题只涉及内置城市表中的一个城市时，交互界面会展示 wttr.in 的目标网址供审批。Xenon 通过同一条 HTTPS 读取通道获取数据，核对地点和当地预报日期，无需 Shell 或模型。其他日期、多城市、指定 MCP 工具等请求仍交给常规任务流程。

## 评测

在工作区根目录的 `build.cfg` 中写入 `build_no=001`，只读模式下输入「读取 build.cfg，只返回 build_no 的值。」。Xenon 可直接根据完整读取回执核对原值 `001`，无需调用模型。

可先用[三项只读工作区任务](docs/evidence/basic-tasks/README.md)检查基础能力。默认用脚本回答验证流程，也可以接入本地模型。答案与来源回执单独核对，结果不计入下方历史 SWE-bench 数据。

固定协议，逐项冻结，任何人可复现：

| 项 | 取值 |
|---|---|
| 协议 | 完全盲测：解题阶段不应用官方 test patch，prompt 不含 FAIL_TO_PASS 名称 |
| 循环 | 单一 `LoopRuntime`；模式只是它的阶段配置 |
| 模型 | `deepseek-v4-flash`，官方 API |
| 判定 | 官方 `swebench` harness；FAIL_TO_PASS 全过且 PASS_TO_PASS 无回归 |
| 重复 | 3 次独立运行取均值；逐次结果公开 |
| 记录时间 | 2026-10-16（v0.9.4 阶段） |

| 样本 | 本轮框架 | 上一代 v0.8.5 |
|---|---:|---:|
| 固定 30 例（seed 20260729） | **62.2%** | 63.3% |
| 零重叠留出集（seed 20261016） | **52.2%** | 46.7% |

> **适用范围**：这两个数字测的是 2026-10-16 的框架，**不是 1.0 的单循环内核**。
> 内核成为默认路径后还没用同一协议重跑；在那之前，请把它们当作「上一代框架的水平」。
> 重跑已列入路线（见 Issues），结果无论好坏都会公开。

完整协议、逐次结果、判定日志与 sha256 归档见 [EVAL_RESULTS](docs/notes/EVAL_RESULTS.md)。

## v1.0 意味着什么

1.0 不是加功能，而是把「凭什么叫完成」这件事收口成可检查的机制：

- **每一轮都进账本**——包括纯对话。`/evidence` 看到的是同一份真相，不是模型自述。
- **只有一条执行与验证链**：7 个同构引擎已删除，模式只是同一个循环的阶段参数。
- **交付有物理边界**：只有 `Finalizer` 能提交；preflight 审计不过就回滚本次 commit。
- **崩溃恢复精确到调用**：`tool_started` 无回执 → 标记「结果未知」并开 debt，绝不自动重放有副作用的调用。
- **凭证静态加密**：Windows DPAPI（可选 keyring），明文只在兜底时出现且被明确标注。
- **界面只有一套**：TypeScript（Ink）前端，构建产物随 wheel 分发；内置编辑器是显式 opt-in，不静默降级。
- **能力双向**：既能用别人的 MCP server，也能**作为 MCP server** 被 Claude Code 等 Agent 调用。

## v1.1 带来了什么

以下截图记录 v1.1 的真实会话。当前开发版的界面和操作入口已有变化。

<p align="center">
  <img src="docs/evidence/component-matrix/img/dashboard-grid.png" alt="两轮真实任务后的 Xenon 面板：只读轮证据为 partial，Diff 显示已验证的 calc.py 补丁，执行过程显示哈希链，证据链完整" width="900">
</p>

上面这张图不是设计稿。`docs/evidence/component-matrix/capture_dashboard.py` 在真实 ConPTY 里启动随包发布的前端（`node frontend/dist/cli.js`），像用户一样键入两轮任务、回答审批卡，再用 headless Chrome 拍下活页面：

| 轮次 | 输入 | 面板显示 |
|---|---|---|
| 1 | `读 README.md 和 calc.py，告诉我 add 函数有什么 bug，先不要改任何文件。` | 4 次 `read` 回执、答案引用文件原文、**证据 `partial`**——它说明自己没跑 pytest，角标与回答一致 |
| 2 | `修复 calc.py 里的 add … 然后运行 python -m pytest tests -q 确认通过。` | `apply_patch` + 审批 + `test_run`、**证据 `verified`**、Diff `M calc.py`、交付 commit `ff28727` |

- **本地面板**——`xenon --dashboard`（或 `/dashboard`）在 `127.0.0.1` 起面板：随机端口 + 每进程 token（没有 token 返回 `401`，`XENON_DASHBOARD=0` 关闭）。≥1400px 四宫格，以下折叠成标签页；终端与浏览器驱动**同一个**内核会话、同一个审批。
- **TypeScript + Ink 前端**随 wheel 预构建分发：跑者动画、欢迎卡、状态栏、审批/计划/提问面板。
- **写入范围契约贯通到验证层**——「先不要改任何文件」不会再为那个文件开出 `file_changed` 债务；相对的「不要修改其他文件」仍保留点名目标可写。
- **点名的读是下限**——「读 README.md 和 calc.py」不会再被分类器改判成闲聊、凭记忆作答，而是走只读工具轮。
- **组件矩阵**：九个真实任务场景，全部从发布入口进入，**54/54** 断言通过，墙钟与真实计费一并记录于 [`docs/evidence/component-matrix`](docs/evidence/component-matrix/)。

<p align="center">
  <img src="docs/evidence/component-matrix/img/dashboard-tabs.png" alt="同一会话在 1400px 以下的标签布局：总览含各模型 token、费用与缓存命中率" width="900">
</p>

## 收录

- [Awesome-MCP-ZH](https://github.com/yzfly/Awesome-MCP-ZH) — 中文 MCP 资源精选（MCP 客户端 → 可验证的终端编码代理）
- [awesome-opensource-ai](https://github.com/alvinreal/awesome-opensource-ai) — 开源 AI 项目清单（Autonomous Coding Agents）
- [awesome-mcp-lists](https://github.com/collabnix/awesome-mcp-lists) — Collabnix 社区 MCP 客户端 / 工具清单
- [awesome-ai-coding-tools](https://github.com/mahmoudsajjadi/awesome-ai-coding-tools) — AI 编码工具 CLI agents 清单

## 常用命令

输入 `/` 直接弹出**命令面板**（支持 `perm` 这类前缀/缩写过滤，`Enter` 补全、再回车执行）；输入 `@` 触发文件路径补全（`↑/↓` 选择，`Tab` 补全）；`Shift+Tab` 在模式间循环。

```text
/evidence     证据链 / kernel ledger / V2 coverage
/goal         目标、阶段、计划、债务
/resume       恢复会话与 ledger pointer
/plan         计划模式（软引导）
/mode         选择模式（单循环的阶段配置：direct / plan-execute / …）
/permissions  审批策略 + 当前会话授权（可逐条撤销）
/memory       跨会话记忆：用户/项目/会话作用域（教训就是记忆记录）
/model        切换模型池里的当前模型
/sessions     会话列表与恢复
/mcp          MCP server 与工具管理
/rewind       回退到回合节点
/fork         从回合节点分叉
/compact      压缩长对话
/tools        查看工具与 capability
```

## 文档

| 主题 | 文档 |
|---|---|
| 操作手册 | [OPERATION_GUIDE](docs/OPERATION_GUIDE.md) · [GUIDE](docs/GUIDE.md)（英文快速开始） |
| 架构设计 / ADR | [ARCHITECTURE](docs/ARCHITECTURE.md) · [ADR 0001](docs/adr/0001-single-loop-kernel.md) |
| Harness / 内核说明 | [HARNESS](docs/reference/HARNESS.md) |
| MCP server（接入其他 Agent） | [MCP_SERVER](docs/reference/MCP_SERVER.md) |
| 外部审计（审计别人的记录） | [EXTERNAL_AUDIT](docs/reference/EXTERNAL_AUDIT.md) |
| 不可逆动作（veto / 审批 / finalizer） | [IRREVERSIBLE_ACTIONS](docs/reference/IRREVERSIBLE_ACTIONS.md) · [威胁模型](docs/THREAT_MODEL.md) |
| 扩展开发 | [EXTENDING](docs/EXTENDING.md) |
| 评测 | [EVAL_PROTOCOL](docs/eval/XENON_EVAL_PROTOCOL.md) · [EVAL_RESULTS](docs/notes/EVAL_RESULTS.md) |
| 真实 TTY 证据 | [docs/evidence](docs/evidence) |
| 组件矩阵（真实任务 + 每场景账本） | [component-matrix](docs/evidence/component-matrix/) |
| 面板设计（端点和安全模型） | [dashboard](docs/design/dashboard.md) |
| 更新日志 | [CHANGELOG](CHANGELOG.md) |
| 文章（工程笔记）/ 复现实验 | [articles](docs/articles/) · [OpenHands 审计复现](docs/evidence/openhands-audit/) |
| 参与贡献（改动落在哪、可认领任务） | [CONTRIBUTING](CONTRIBUTING.md) |

## 社区资源

[Xenon: Making an Agent’s “Done” Checkable](https://code.koa.coach/xenon) 是 [SaumilBapat](https://github.com/SaumilBapat) 使用 Koa Code 和 AI 编写的英文图解指南。新维护者可以跟着源码链接，先看[账本如何记录一次执行](https://code.koa.coach/xenon#chapter-ledger-is-the-record)，再看 [Xenon 如何审计其他 Agent](https://code.koa.coach/xenon#chapter-auditing-another-agent)。

这份指南由社区独立维护。[讨论区 #523](https://github.com/xianyu-sheng/Xenon/discussions/523) 分享的版本基于 [`557e1d4`](https://github.com/xianyu-sheng/Xenon/commit/557e1d4275fbb324cb494ec268ac230e39d71bca)，部分内容可能与 `main` 不同。

## 诚实边界

- **这是 research beta。** 机制齐备、有真实 TTY 与真实任务的证据，但覆盖面仍窄；
  内核路径没重跑 SWE-bench，也没有多用户/长周期验证。生产环境请用成熟工具。
- **哈希链证明过程，不证明结论。** 它能发现损坏、单点篡改与重排；防不住有写权限的人整链重算，除非启用可选的 HMAC 锚点。
- **abstain 是产品行为。** 无法确定性验证的语义要求不会被包装成 pass。
- **审批是单次调用上的人类裁决——不是 sandbox，也不是安全证明。** 批准 `run X` 只表示「我接受这一次调用」，不表示「引出这次调用的内容是可信的」。不可信代码请用 OS/容器级隔离，外部 MCP server 在受控环境运行。见 [不可逆动作](docs/reference/IRREVERSIBLE_ACTIONS.md)。
- **SWE-bench 数字有样本和预算限制。** 请按 EVAL_RESULTS 的协议阅读，不要把 30 例子集当成榜单结论。

## License

MIT
