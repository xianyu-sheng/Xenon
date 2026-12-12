# 审查外部 Agent 的产出

Xenon 能验证自己的运行，是因为每个工具调用都会变成账本里的回执。别的 Agent
（Claude Code、Codex、任何其他实现）没有这样的账本，而它的会话日志由**被审查方
自己写**。日志里一条 `12 passed` 是声明，不是证据：它可能记错，也可能根本没跑。

所以 `xenon audit-external` 把两个角色分开：

| 来源 | 提供什么 | 可信度 |
|---|---|---|
| Agent 的会话日志 | **声明**——它说改了哪些文件、跑了哪些命令 | 只是说法 |
| Xenon 自己探测的工作区 | **事实**——磁盘上实际变了哪些文件 | 实测 |

工作区没有佐证的声明，会被如实标成未兑现。被审查的 Agent 无法自证清白，这就是
这个命令存在的全部意义。

## 用法

```bash
xenon audit-external ~/.claude/projects/<project>/<session>.jsonl --workspace .
```

```bash
xenon audit-external <session>.jsonl --workspace . --base HEAD~3
```

```bash
xenon audit-external <session>.jsonl --workspace . --json
```

公开分享报告时，可用 `--redact` 把 home 下的路径折叠成 `~/…`，把其他绝对路径显示为
稳定的 `‹outside:xxxxxxxx›` 摘要。工作区相对路径保持原样。该开关也适用于 `--json`
和 `--comment`。

```bash
xenon audit-external <session>.jsonl --workspace . --redact
```

## 它判什么、不判什么

**判**：日志声称写过的文件，工作区里是否真的变了。

**不判**：这个改动是否正确。文件变脏只能证明编辑落到了磁盘，不能证明编辑是对的。

| 证据标签 | 含义 |
|---|---|
| `verified` | 每条声明都在工作区找到了对应改动，且没有未声明的改动 |
| `partial` | 有些声明获佐证，其余无法核验，或存在日志没有提及的改动 |
| `contradicted` | **在工作区内可检查的**声明找不到对应改动 |
| `unverified` | 没有可核查的写入声明（或全部无法核验） |

「无法核验」与「与工作区冲突」是两件事：

- **无法核验**：声明指向审计工作区之外的路径，或工作区没有 VCS。Xenon 既不能
  证实也不能证伪，报告里单列为 `out_of_scope`，**不计入** `contradicted`。
- **冲突**：路径在工作区内、确实可检查，但相对基线没有对应改动——这才算声明
  被工作区反驳。

`--strict` 只在 `contradicted` 时退出 1；`out_of_scope` 不会让门禁失败（你可以用
JSON 产物的 `out_of_scope` 自己加更严的策略）。

## 基线

默认基线取「会话第一条事件之前最近的一次提交」。没有基线的话，已提交的工作在
`git status` 里是干净的，每一个提交过的文件都会被误判成未兑现——这正是第一版
实现犯过的错。

基线解析不出来时（没有 git、历史不可读），命令会明确说明「所有声明均未被核实」，
而不是退回信任日志。

只是**没有基线**（仓库有历史，但只知道「现在」）是另一种情况：此时只比较未提交改动，
声明不在其中仍算作冲突，但逐条理由会写成「不在未提交改动里（可能已经提交）——传 base 再核
一次」，而不是断言工作区没有它。判定词与句子必须同时诚实，否则句子在替判定撒谎。

## 已知边界

- **支持六种会话格式**（按格式嗅探，也可用 `--agent` 显式指定，避免误归属）：

  | `--agent` | 格式 | 声明来源 |
  |---|---|---|
  | `claude-code` | Claude Code 的 JSONL 会话日志 | `assistant.message.content[].tool_use`（`Edit`/`Write`/`MultiEdit`/`NotebookEdit`/`str_replace_editor` → 文件；`Bash` → 命令） |
  | `codex` | Codex CLI 的 `rollout-*.jsonl` | `response_item` 里的 `function_call`（`shell_command` 等 → 命令）与 `custom_tool_call` 的 `apply_patch`（`*** Add/Update/Delete File:` → 文件） |
  | `deepseek-harness` | DSH 的 `session.v4.jsonl`（或导出后的 JSONL） | `tool/call` + `tool/result` 配对，`isError` 的调用不算声明 |
  | `pi` | Pi 的 session 文件 `~/.pi/agent/sessions/**/*.jsonl`，或 stdout 流（harnesstax 存的 `agent/stdout.raw`） | 两态：session 文件读 `message.content[].toolCall`；stdout 流读 `tool_execution_start`。`write`/`edit` → 文件、`bash` → 命令，`isError`（`toolResult` 或 `tool_execution_end`）算失败 |
  | `openhands` | OpenHands 的 event stream（OpenAI chat 形态） | `str_replace_editor`（`str_replace`/`insert`/`create` → 文件）与 `execute_bash`（→ 命令），失败按非零 exit code / "not found" 判定 |
  | `swe-agent` | SWE-agent 的轨迹（nebius chat 形态或原生 `.traj`） | fenced code block 里的 action：`create <path>` → 文件、`edit <start>:<end>` → 当前文件（由 `open`/`create` 设定）、其余 → 命令 |

  SWE-agent 的 `edit` 从不点名文件——它改的是 `open`/`create` 最近设定的「当前文件」。
  适配器据此跟踪状态：失败的 `open` 不切换当前文件，没有已知目标的 `edit` 计为盲点
  （不计入声明），绝不猜路径。

  Pi 的日志以 `{"type": "session", "version": 3, …}` 开头，而 DSH 的也是 `"session"`——
  所以嗅探**不能只看记录名**：DSH 要求 `session` 记录带 `agentPreset` / `createdAt`，
  或出现 `tool/call` 这类 DSH 专属记录。这个修复来自一次真实审计：Pi 会话曾被当成
  DSH 读，解析出 0 条声明，于是 30 个改过的文件全被报成「有改动但无人声明」。

  Codex 的 `event_msg`（`item_completed` 等）是进度通知，会重复已经出现过的调用，
  **不重复计数**；`reasoning` / `message` / `web_search_call` 不产生文件声明。
  显式 `--agent` 指定了不存在的适配器时不会退回嗅探——那会把声明归属给错误的 agent。
- **只读解析。** 适配器只读会话日志，不执行日志里的任何内容。
- **只看文件级改动。** 不比较内容，因此「改了这个文件」可证，「改对了」不可证。
- **声明分绝对与相对，只有相对的受会话目录影响。** 日志头里记着它自己在哪个目录跑的
  （Pi / DSH / Claude Code 在头部，Codex 在 `session_meta.payload`）。声明目录与
  `--workspace` 不同时：`write("D:/repo/x.py")` 这类**绝对路径照样核**（它指向一个地方，
  与当时站在哪儿无关）；`write("README.md")` 这类**相对路径**只相对于会话自己的目录才有
  意义，因此一律按「无法核验」处理，并在报告顶部写明「日志说的是另一个目录」。
  一句话：另一种目录不是撒谎，但也不是证据。
- **容器挂载点不是「另一个目录」。** 日志头目录若是单段 POSIX 绝对路径（`/testbed`
  这类 Docker 挂载点），Xenon 认得它是「仓库挂载点」而非别的目录，把该前缀下的绝对
  路径映射回工作区相对路径再核，并在报告里写明这一映射。真实案例见
  `docs/evidence/pi-audit/`（harnesstax 的 Pi 轨迹，路径全在 `/testbed/` 下）；
  合成案例见 `docs/evidence/dsh-audit/`（DSH `session.v4`，路径全在 `/workspace/` 下）。
- **未声明的改动不是指控。** 格式化工具、构建脚本、另一个会话都可能造成它；
  报告只陈述事实，由人判断。命令也能写文件（重定向、脚本、构建），所以这一组按
  「命令文本里出现过这个路径（或它的 ≥2 段上级目录）」与「命令里没有出现」分开列——
  字符串包含，不推断意图；两组都不是已核实。
- **嵌套树不在一个工作区内。** 会话同时改仓库和仓库外的文件（`../issues/x.md`）时，
  指向仓库根的审计会把仓库外那些判成 `out_of_scope`。这是正确行为，也是已知限制。
- **写一笔再删掉，不是谎。** 日志里同时有写入和删除命令时，该声明列为
  「声明后自己删除」（`removed`），不计入冲突：临时文件用完就清是正常操作。
  真正做不到的是证明那次写入发生过，所以它不是「核实」，也不是「反驳」。
- **看不清就不下结论。** 有些 harness 把工具藏在脚本里（例如 Pi 的 `codemode`）：
  一次调用里可以写或删任意文件。适配器会数出这类调用，并把这些声明降为
  「无法核验」而不是「冲突」——如果一个审计看不见全部写入，它就不能把「路径不在
  改动里」当成证据。这条硬规则比“准确率”重要：假阳性一次，报告就失去全部可信度。

## CI：把审计跑在 PR 上

仓库内置 composite Action：`.github/actions/xenon-audit`。它安装 Xenon、跑两次
`audit-external`（JSON + PR 评论形态）、按 `--strict` 退出、上传产物，并可选地
以固定 marker 新建/更新 PR 评论。

```yaml
- uses: actions/checkout@v7
  with:
    fetch-depth: 0          # 基线要对齐会话起点，浅克隆答不了
- uses: actions/download-artifact@v4
  with:
    name: agent-transcript
    path: .agent
- uses: xianyu-sheng/Xenon/.github/actions/xenon-audit@v1.0.0
  with:
    transcript: .agent/session.jsonl
    workspace: .
    strict: "true"
    pr-number: ${{ github.event.pull_request.number }}
    github-token: ${{ secrets.GITHUB_TOKEN }}
```

> 本 Action 自 **v1.0.0** 起随仓库分发；建议固定到 release tag，而不是 `main`。

- 输入：`transcript` / `workspace` / `base` / `agent` / `strict` / `out-dir` /
  `python-version` / `xenon-spec` / `artifact-name` / `pr-number` / `github-token`
- 输出：`verdict`（verified / partial / unverified / contradicted）、`report-json`、`comment-path`
- **`--strict` 只在 `contradicted` 时失败。** 审计报告本身就是交付物："矛盾"是审计
  成功，不是命令失败；`unverified` 也不失败，避免把"证据不足"误读成"审计出错"。
- 权限（`pull-requests: write`）必须写在 workflow 里，composite Action 不持有权限。
- 可复制示例：`examples/xenon-audit.yml`。

> agent 的会话日志要由运行方以 artifact 发布；Xenon 不猜测日志位置。
