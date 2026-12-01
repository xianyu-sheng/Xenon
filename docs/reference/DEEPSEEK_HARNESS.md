# 接进 DeepSeek Harness（以及任何别的 agent）

两条路，成本从低到高。**先读第 0 节**——里面的事实是从它自己的安装包里读出来的，
不是猜的；换版本后请复核，复核方法也在里面。

## 0. 我们核过的事实（2026-12-01 · `D:\DeepSeek Harness` · Electron 44.7.0）

| 事实 | 依据 |
| --- | --- |
| 桌面应用，**Cordis 插件树** | `~/.dsh/profiles/desktop/cordis.patch.yml`、`package.json` 里的 `dsh.profile.bundles`、`@deepseek-ai/dsh-*` 包 |
| **是 MCP 客户端** | 包 `@deepseek-ai/dsh-mcp-client`（0.2.1-rc.5）、`@deepseek-ai/dsh-mcp-resources`；工具以 `mcp__<serverName>__<tool>` 命名 |
| 会话日志 | `~/.dsh/sessions/<workspace>/<sessionId>/session.v4.jsonl.zstd`（zstd 压缩的 JSONL） |
| 记录形状 | `tool/call{callId,name,arguments(JSON 字符串)}` ↔ `tool/result{message{toolCallId,isError}}` |
| 它自己的沙箱 / 审批 | `sandbox/mode: workspace-write`、`approval/policy: never`、`dsh-sandbox-windows-acl` |
| 工具面（真实会话统计） | `web_fetch / pwsh / read / grep / web_search / write / edit / todo_write / subagent …` |

复核方法（自己再核一遍，两分钟）：

```bash
python - <<'PY'
import json, struct
raw = open(r"D:\DeepSeek Harness\resources\app.asar", "rb").read()
_, header_size, _s1, json_size = struct.unpack("<4I", raw[:16])
header = json.loads(raw[16:16 + json_size].decode("utf-8"))
seen = set()
def walk(node, prefix=""):
    for name, meta in node.get("files", {}).items():
        path = f"{prefix}{name}"
        if "files" in meta:
            walk(meta, path + "/")
        else:
            seen.add(path)
walk(header)
print("\n".join(sorted(p for p in seen if "dsh-mcp" in p or "sandbox" in p))[:2000])
PY
```

## 1. 事后审计（零接入成本，现在就能用）

它不需要装任何东西，只要一段会话日志：

```bash
xenon audit-external ~/.dsh/sessions/<ws>/<id>/session.v4.jsonl.zstd --workspace <repo>
```

输出是「它说做了什么」vs「工作区实际是什么」：`matched` / `contradicted` / `out_of_scope`，
外加它改了却没声称的路径。协议与判定口径见 [VERDICT_PROTOCOL](../eval/VERDICT_PROTOCOL.md)。

zstd 解压优先用 Python 3.14 的标准库，其次 `zstandard` 包，最后 `zstd` 可执行文件；
三者都没有时会直接说怎么装，不会假装「它什么都没做」。

## 2. 事中裁决（要改它的配置，一次）

`xenon mcp-serve` 提供四个核对类工具（外加一个可选的「把活交给 Xenon」）：
`xenon_verify` / `xenon_evidence` / `xenon_blocking_reason` / `xenon_audit`。

它的 MCP 客户端配置在 profile 的 patch 层里（`~/.dsh/profiles/desktop/cordis.patch.yml`），
按 `@deepseek-ai/dsh-mcp-client` 的说明，最小配置是：

```yaml
- id: mcp-xenon
  name: '@deepseek-ai/dsh-mcp-client'
  config:
    serverName: xenon
    transport: stdio
    command: xenon            # Windows 上写 xenon.exe 的绝对路径
    args: ['mcp-serve', '--workspace', 'D:/path/to/repo', '--permission', 'read-only']
    failOnStartupError: true  # 接不上就报错，而不是悄悄少一批工具
```

注册后它的工具名是 `mcp__xenon__xenon_verify`、`mcp__xenon__xenon_evidence` …

权限：`xenon mcp-serve` 默认 **read-only**，而 `xenon_verify` 只做核对、不写任何东西，
所以这条线**不需要给它写权限**——它问「算数吗」，Xenon 只用自己探测到的事实回答。

### 它该怎么用（一句话提示词）

> 每次声称「我改好了」之前，调用 `xenon_verify` 把你要声称的 `file_changed` / `file_created`
> 传进去；`contradicted` 或 `out_of_scope` 的条目不要写成已完成。

这条提示词是 S1 的全部价值：**模型自己会去问，因为问了它才有依据**。

## 3. 边界（写在这里，免得来回讨论）

- **沙箱不重叠**：它有 `workspace-write` + Windows ACL + 审批策略，比 Xenon 的 `process`
  后端成熟。分工是「它们管关笼子，我们管算账」。
- **不替代它的循环**：Xenon 不接管它的工具执行，只在旁边核对。接管是另一条路（S3 插件），
  代价是跟随上游版本，暂不承诺。
- **日志不出本机**：`audit-external` 只在本机读文件；报告只出路径与计数，不出文件正文与命令原文。

## 4. 新接一个 agent 要做什么

**一个 adapter**：一个记录读取器 + 一张 `ToolSemantics` 表（哪些工具写文件、哪个参数是路径、
哪些是 shell）。`xenon/external.py` 里的 `ClaimBuilder` 负责其余的一切，
`tests/test_external_deepseek.py::test_every_adapter_keeps_the_same_contract` 会盯住这个契约。

现有三个：`claude-code`、`codex`、`deepseek-harness`。
