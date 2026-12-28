# Xenon 作为 MCP server — 操作手册

`xenon mcp-serve` 通过 stdio 暴露四个**核对类**工具（外加一个可选的"把活交给 Xenon"），
让其他 Agent（Claude Code、Codex、DeepSeek Harness 等）
在不放弃证据链的前提下调用 Xenon。

它和 `xenon mcp`（管理 Xenon 自己的 MCP **客户端**）是两件事：前者是 Xenon 提供能力，
后者是 Xenon 使用别人的能力。真实握手记录见
[docs/evidence/mcp-claude-integration](../evidence/mcp-claude-integration/README.md)。

## 1. 前置条件

- 已安装 Xenon（wheel 或源码），`xenon --version` 可执行；
- 目标工作区路径存在；
- 若要用 `xenon_run_task`，需要已配置模型（`/setup` 或环境变量）。

`xenon_evidence` 与 `xenon_audit` 不调用模型。

## 2. 启动

```bash
xenon mcp-serve --workspace /path/to/repo --permission read-only
```

| 参数 | 默认 | 说明 |
|---|---|---|
| `--workspace` | 当前目录 | 服务器允许触达的根目录 |
| `--permission` | `read-only` | 权限上限：`read-only` / `auto-edit` / `scoped` / `bypass` |
| `--allow-any-workspace` | 关 | 允许跨根目录选择工作区和输入文件 |
| `--model` | 配置里的默认模型 | 传给内核的模型 id 或 models.yaml 别名 |
| `--ledger-dir` | `~/.xenon/ledger` | `xenon_run_task` 的账本目录 |

默认只读取服务器工作区或账本目录中的账本、结果快照和审计日志。相对文件名优先在所选工作区查找，
随后查找服务器工作区和账本目录。会话查询的相对目录从服务器工作区解析。
外部日志可以复制到工作区，或在启动时用 `--ledger-dir` 指定专用目录。
会话列表跳过符号链接。仅在信任客户端且需要跨根目录访问时启用 `--allow-any-workspace`。

**权限是 fail-closed 的**：服务器以 `read-only` 启动时，任务只能读取；写入/命令会被内核拒绝。
单次调用可以把权限**降低**，不能超过服务器上限。需要写入时由 Operator 显式启动为
`--permission auto-edit`。MCP 没有交互式审批面板，因此需要人工审批的调用会直接失败并返回原因，
而不是挂起等待。

## 3. 工具

一句话分工：**它决定做什么，Xenon 回答「算不算数」。**

| 工具 | 什么时候用 | 返回 |
|---|---|---|
| `xenon_verify` | **事中**：我改了这几个文件 / 跑了这条命令——算数吗？ | 逐条 `matched` / `contradicted` / `out_of_scope`，外加 `unclaimed_changes`（改了却没声称的）；没有基线时给 `baseline_missing` + `how_to_fix`；`base: "auto"` 用**服务进程启动时刻**那一次提交 |
| `xenon_evidence` | 读一份账本，把这一轮发生过什么读回来 | phase、evidence、claims↔receipts、实际运行的调用、完整性；`scope: "session"` 时每份账本一行（跨轮：哪几轮没交付） |
| `xenon_blocking_reason` | 这一轮为什么没交付、下一步做什么 | 结论 + 最多 5 条决定性事实 + `next_step`（与 `xenon replay --why` 同源） |
| `xenon_audit` | **事后**：审计另一个 Agent 的会话日志 | claims / contradictions / out_of_scope / gaps |
| `xenon_run_task` | 可选：把整个任务交给 Xenon 自己跑 | `task_id` / `phase` / `accepted` / `evidence` / `answer` / `debt` / `ledger` / `proof`（`claims` · `satisfied` · `verified_paths`）；未交付时额外给 `blocking`（`reason` + ≤5 条事实 + `next_step`）；模型调用崩掉时给 `phase: failed` + `error`（分类过的信封，含 `retryable`） |

**`base: "auto"` 是什么**：客户端通常不知道本场开工前是哪个 commit，于是永远空手。`auto`
让服务端用**自己能观测到的那个时刻**——进程启动——去取 `commit_before(start)`，并把结果
回写在 `base_source`（`server started 2026-12-02T10:22:32, commit 7cd7c71 or earlier`）。

它**不是默认值**，因为它只对「一个会话一个服务进程」的宿主（Pi 就是）等价于会话起点；
长驻服务会比任何一场会话更早，基线更老 → 可能把别的会话的改动算进来（假阳性）。
所以：要显式请求，并看 `base_source` 自己判断。取不到提交时仍然是 `baseline_missing`，
`how_to_fix` 说明它试的是哪个时刻。

`xenon_verify` 的边界（写在返回里，不写在文档里让人猜）：

- 声明在工作区外 → `out_of_scope`，**不是** `contradicted`（"我核不了" ≠ "你撒谎了"）；
- 没有 VCS → 全部 `unverifiable` 并说明原因；
- 不传 `base` → 只比较未提交改动：返回体里 `baseline_missing: true`、
  `how_to_fix` 给出该传什么。判定词仍照协议（协议把「不在未提交改动里」算成 `contradicted`，
  见 `docs/eval/VERDICT_PROTOCOL.md` §三），但句子改说真话：`answer` 和逐条 `reason`
  不再断言「工作区没有这个改动」（它可能已经提交了）；
- `target` 是目录 → 直接报错并点名第几条声明，而不是拿一个文件夹去比对变动集
  再回一句 `contradicted`；
- 命令只**原样回显**在 `commands_not_verified` 里：一份对话记录没有对应回执，不构成证据。

**路径怎么解释**：`xenon_evidence` / `xenon_blocking_reason` / `xenon_audit` 的文件参数
先按工作区解析，再退回服务器进程的 cwd——调用方写的是工作区相对路径（`xenon_run_task`
返回的就是），不是它猜不到的服务端 cwd。找不到时报错会把**两个候选路径**都列出来。

每个 `xenon_run_task` 都经过内核、都写 append-only 账本；返回的 `ledger` 可直接交给
`xenon_evidence` 或 `xenon report`。MCP 不会被当成绕过验证的通道。

**运行死在半路也不算无记录**：`task_id` 在跑之前就定下（`mcp-xxxxxxxx`），所以模型调用失败、
进程异常都能报出账本路径，失败原因也已写进那条账本。之后用 `xenon_blocking_reason`
读同一份账本，拿到的 `next_step` 与崩溃当时返回的**逐字相同**（`kernel/failure_advice.py`
一份实现，两个读者）。

**`blocked` 也有话说**：未交付的运行直接在同一个返回体里带 `blocking`（原因 + 最多 5 条
决定性事实 + `next_step`），数据来自 `xenon replay --why` 那份投影。一次调用就够，
不用再补一轮 `xenon_blocking_reason`。

**`code` 是给程序读的那一半**：`blocking.code` 是一个封闭的判定词，和 `reason` 那句人话
并列——一个要决定「去要授权、换权限、还是放弃」的客户端，不该靠解析英文散文（原文实测
是 `escalation needs an approver: … re-run with --permission bypass or from a TTY（范围：edit）`）。

| `code` | 意思 | 该做什么 |
|---|---|---|
| `needs_user_input` | 等用户回答问题 | 交给用户 |
| `needs_approver` | 需要一个能批准的人/终端 | 提高 `--permission`，或在 TTY 下重跑 |
| `permission_denied` | 权限模式明确拒绝 | 同上，或改由调用方自己做 |
| `budget_exhausted` | 步数/token 用尽 | 拆小任务或调 `max_steps` |
| `plan_invalid` | 计划不合格 | 改任务描述 |
| `llm_unavailable` | 模型通道不可用（失败运行的 `failure.kind`） | 换 provider；不可重试的不要重试 |
| `unknown` | 旧账本没记原因 | 读 `reason`，别猜 |

`code` 在**产生原因的地方**写入账本（策略决定、终态转移），不是事后从句子反推：
旧账本没有这个字段就老老实实报 `unknown`。

**跨轮问题一行一轮**：`xenon_evidence` 默认读一份账本（一轮）。要回答「这 8 轮里哪几轮没交付」，
以前只能调 8 次再自己聚合——那正是这份报告本身想避免的信息洪流。现在 `scope: "session"`
返回每份账本一行：

```json
{"scope": {"kind": "session", "directory": "…/.xenon/ledger", "ledgers": 5},
 "turns": [
   {"ledger": "mcp-77b85149.jsonl", "delivered": false, "phase": "blocked",
    "evidence": "abstained", "code": "needs_approver", "open_debt": 0, "events": 41},
   …]}
```

读的是磁盘上已有的账本（同一套 `why()` 投影），不新增存储、不新增工具；某一份读不出来就
单独标 `readable: false`，不会把整份跨轮答案清空。

**`proof` 里带分母**：交付的运行的 `proof` 不只给 `claims` / `satisfied` 数字，还给
`obligations`（`id` / `kind` / `target` / `status` / `fact_ids`）——`evidence: verified` 旁边
必须有「撑起它的是什么」。一个只绑了 `no_stray_changes` 的运行和一个把改动绑到
`fact-file-*` 的运行，不该只能从一个词里区分。

**这个 server 用哪个模型**：按 `~/.xenon/models.yaml`（优先 `roles.planner`），与
`xenon exec` 完全同一条解析路径，见 [HARNESS](HARNESS.md)。换 provider 就是改那份配置——
`provider` / `base_url` / `api_key` 都是条目字段，代码里没有写死任何一家。

## 4. 接入客户端

### Claude Code

```bash
claude mcp add xenon -- xenon mcp-serve --workspace /path/to/repo --permission read-only
claude mcp list        # 期望看到 ✔ Connected
claude mcp get xenon   # Scope / Type / Status
```

Windows 下 `xenon` 需要写成 `xenon.exe` 的绝对路径，或把 Python Scripts 目录放进 `PATH`。

在会话中使用时，工具名形如 `mcp__xenon__xenon_run_task`。**MCP server 在会话启动时加载**：
新注册后需要重开会话（或在支持的产品里执行一次重新加载），否则看不到工具。

移除：

```bash
claude mcp remove xenon -s local
```

### 项目级 `.mcp.json`

```json
{
  "mcpServers": {
    "xenon": {
      "command": "xenon",
      "args": ["mcp-serve", "--workspace", "/path/to/repo", "--permission", "read-only"]
    }
  }
}
```

## 5. 首次联调（30 秒）

1. `claude mcp list` 显示 `✔ Connected`；
2. 在会话里问一句「用 mcp__xenon__xenon_evidence 读一下最近的账本」；
3. 让模型调用 `xenon_run_task` 跑一个只读任务（例如「列出 src/ 下的文件」），
   确认返回里 `phase=finalized` 且 `ledger` 路径存在；
4. 用 `xenon report <ledger>` 复核同一份账本。

## 6. 排错

| 现象 | 原因 | 处理 |
|---|---|---|
| `✘ Failed to connect` | 命令路径不对 / `xenon` 不在 PATH | 用绝对路径重注册；先手动跑一次 `xenon mcp-serve ...` 看是否有输出 |
| 连上了但看不到工具 | 会话启动早于注册 | 重开会话；确认 `tools/list` 返回五个工具（任务 + 四个核对） |
| `tools/call` 返回 permission 错误 | 服务器上限是 `read-only`，而任务需要写入/命令 | 以 `--permission auto-edit` 重启服务器，或在只读任务里换一种问法 |
| 调用一直不返回 | 长任务受客户端超时约束 | 缩小任务、拆分调用；`xenon_run_task` 是同步的 |
| 审计结果大量 `out_of_scope` | 声明落在 workspace 之外或没有 VCS | 让 `--workspace` 覆盖被审计的工作区，并在有 git 历史的仓库里审计 |
| 客户端先发 `server/discover` 得到 `-32601` | 新版本客户端的发现式探测 | 客户端会自动回退到 `initialize`；不影响使用，见 Issues |

## 7. 协议

JSON-RPC 2.0，stdio，每行一个 JSON 对象。stdout **只**承载协议消息，诊断信息全部走 stderr。

支持的方法：`initialize`、`server/discover`、`ping`、`tools/list`、`tools/call`、
`shutdown`，以及通知 `notifications/initialized`。

### 版本与能力

| 项 | 取值 | 说明 |
|---|---|---|
| 协商上限 | `2025-11-25` | 客户端请求更高版本时，我们回自己的上限（协议要求），并在 `server/discover` 里回显 `requestedProtocolVersion`，不假装支持 |
| 可协商版本 | `2025-11-25` / `2025-06-18` / `2025-03-26` / `2024-11-05` | 旧客户端不发 `server/discover`，直接 `initialize`，行为不变 |
| `capabilities` | `{"tools": {"listChanged": false}}` | **只有**有 handler 的能力。resources / prompts / logging / subscriptions / elicitation / tasks 一律不宣告 |
| `server/discover` | 无会话 | 不需要先 `initialize`，不改任何状态，返回 `protocolVersion` / `supportedProtocolVersions` / `capabilities` / `serverInfo` / `instructions` |

说清楚「不支持」比假装支持便宜得多：`2025-11-25` 里有些能力是客户端先看 `capabilities`
再决定是否使用的，我们没实现就不宣告，客户端自然不会用；真发来没有 handler 的方法，
回的是 `-32601 method not found`，而不是半路崩掉。

`server/discover` 的真实握手（Claude Code 2.1.319，2026-11-12）：
客户端先发带 `_meta.io.modelcontextprotocol/protocolVersion` 的探测，收到 `-32601`
后退回 `initialize` —— 现在第一条就有答案了。

## 8. 已验证

节点验收（真实 stdio，模型为配置中的 DeepSeek 端点）：

- `initialize` 协商到 `2025-06-18`，`serverInfo = {name: xenon, version: 1.2.0}`；
- `tools/list` 返回三个工具（那是当时的数量；工具面现在已收口到五个，见 §3）；
- `xenon_run_task("只回复两个字：可以")` → `phase=finalized`，`accepted=true`，
  `evidence=unverified`（纯回答没有可核对的声明，这是预期标签），12.3s，返回账本路径；
- `xenon_evidence` 读取真实账本 → `finalized / verified`；
- `xenon_audit` 读取 Claude Code 会话 → `partial`，177 条声明、0 contradiction、10 条 out_of_scope。

Claude Code 端到端（2026-11-12，Claude Code 2.1.319）：

- `claude mcp list` → `xenon: … ✔ Connected`；
- 真实握手记录：[docs/evidence/mcp-claude-integration/transcript.txt](../evidence/mcp-claude-integration/transcript.txt)。

## 9. 边界

- **单线程**：一个任务运行期间，其他请求排队；长任务受客户端自身超时约束。
- **没有审批 UI**：需要人工授权的调用直接失败（fail-closed），错误信息会说明原因。
- **模型必需**：`xenon_run_task` 使用配置中的模型；`xenon_evidence` / `xenon_audit` 不调模型。
- **证据标签照原样返回**：`verified` / `partial` / `unverified` / `contradicted` 不会被 MCP 层改写。
- **不是沙箱**：MCP 只暴露 Xenon 的能力边界；服务器本身仍应在受控环境运行。
