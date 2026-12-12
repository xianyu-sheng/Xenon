# 把 Xenon 接进别的 agent（Pi / Claude Code / Codex / DeepSeek Harness）

两条路，成本从低到高：

| 路 | 它要做什么 | 你能得到 |
| --- | --- | --- |
| **事后审计** | 什么都不用装，只要一段会话日志 | `xenon audit-external <log>`：它说做了什么 vs 工作区实际是什么 |
| **事中裁决** | 把 `xenon mcp-serve` 注册成 MCP server | 模型自己调 `xenon_verify` 核对，`contradicted` 的不会写成"已完成" |

四个只读工具（外加一个可选的"把活交给 Xenon"）：

```
xenon_verify          我改了这些文件——算数吗？（逐条 matched / contradicted / out_of_scope）
xenon_evidence        把这一轮账本读回来
xenon_blocking_reason 为什么没交付、下一步做什么
xenon_audit           审计别的 agent 的会话日志
xenon_run_task        可选：整个任务交给 Xenon 自己跑
```

---

## Pi（已实测：`connected, 5 tools`）

Pi 本身就支持 MCP，一条命令：

```bash
pi mcp add xenon -- "D:/Xenon/.venv/Scripts/xenon.exe" mcp-serve --workspace "D:/Xenon" --permission read-only
pi mcp list
# xenon: connected, 5 tools (codemode, global)
#   tools: xenon_run_task, xenon_verify, xenon_evidence, xenon_blocking_reason, xenon_audit
```

MCP server 在**会话启动时**加载：注册后新开一个会话，工具才会出现（或会话里 `/reload`）。
之后模型能用 `mcp__xenon__xenon_verify`，你也能在 `~/.pi/agent/mcp.json` 里看到这条。

为什么先接 Pi：它是我们**日常开发 Xenon 的那个 harness**。接上之后每一轮改动都能被 Xenon 自己核一遍，
反馈回路最短——而且这是「有外部 harness 在用」的第一个真实数据点。

---

## Claude Code

```bash
claude mcp add xenon -- xenon mcp-serve --workspace /path/to/repo --permission read-only
claude mcp list        # 期望 ✔ Connected
```

Windows 下 `xenon` 要写成 `xenon.exe` 的绝对路径，或把 Python Scripts 目录放进 `PATH`。
工具名形如 `mcp__xenon__xenon_verify`。完整手册见 [MCP_SERVER](MCP_SERVER.md)。

## Codex

Codex 读 `~/.codex/config.toml` 的 `[mcp_servers.<name>]`，shape 与上面一致（command + args）。
审计它的会话日志：`xenon audit-external ~/.codex/archived_sessions/rollout-*.jsonl`。

---

## DeepSeek Harness（有插件市场的路径）

### 核实过的事实（2026-12-01 · 阅读它自己的安装包，不是猜的）

| 事实 | 依据 |
| --- | --- |
| 桌面应用，**Cordis 插件树** | `~/.dsh/profiles/desktop/cordis.patch.yml`、`package.json` 的 `dsh.profile.bundles`、`@deepseek-ai/dsh-*` |
| **是 MCP 客户端** | 包 `@deepseek-ai/dsh-mcp-client`（0.2.1-rc.5）；工具名 `mcp__<serverName>__<tool>` |
| 会话日志 | `~/.dsh/sessions/<workspace>/<sessionId>/session.v4.jsonl.zstd` |
| 记录形状 | `tool/call{callId,name,arguments}` ↔ `tool/result{message{toolCallId,isError}}` |
| 它自己的沙箱 / 审批 | `sandbox/mode: workspace-write`、`approval/policy: never`、`dsh-sandbox-windows-acl` |
| **插件市场不是封闭商店** | 市场 = 一个 JSON 索引文件（format 1），用户自己「Add index source」；安装目标支持 npm 与 commit-pinned 的 `git+https` |

### 装法一：插件市场（一次点击）

1. Plugins → More（Experimental plugins）→ 打开 **Custom plugin markets**；
2. Discover → **Add index source**：
   `https://raw.githubusercontent.com/xianyu-sheng/Xenon/main/integrations/dsh-market/index.json`
3. 搜 `xenon` → **Install**。

索引在 [`integrations/dsh-market/`](../integrations/dsh-market/)，由 `make_index.py` 生成
（git 源必须钉 40 位 commit，所以发版时要重跑），并用 DSH 自己的校验器验过格式。

### 装法二：手动加一行

`~/.dsh/profiles/desktop/cordis.patch.yml`：

```yaml
- insert:
    - id: mcp-xenon
      name: '@deepseek-ai/dsh-mcp-client'
      config:
        serverName: xenon
        transport: stdio
        command: !!js "process.env.XENON_BIN || (process.platform === 'win32' ? 'python' : 'xenon')"
        args: !!js "(process.env.XENON_BIN ? ['mcp-serve'] : (process.platform === 'win32' ? ['-m', 'xenon', 'mcp-serve'] : ['mcp-serve'])).concat(['--workspace', process.env.XENON_WORKSPACE || process.cwd(), '--permission', 'read-only'])"
        toolCallTimeoutMs: 120000
        failOnStartupError: true
```

Windows **零配置**：DSH 是 Electron 应用，读的是**持久化**环境变量——pip 的 Scripts 目录常常只加在
终端会话里、不在持久化 `PATH` 上，所以旧的默认 `command: 'xenon'` 会解析不到、MCP 起不来
（`failOnStartupError: true` 会明说，不会静默少工具）。现在的默认在 Windows 上走
`python -m xenon`，只依赖 `python` 在 `PATH` 上，不需要手动设 `XENON_BIN`；POSIX 仍是 `xenon`。
想显式覆盖时，`XENON_BIN` 指向 `xenon`/`xenon.exe` 的绝对路径：

```bash
setx XENON_BIN "C:\Users\<you>\AppData\Roaming\Python\Python314\Scripts\xenon.exe"
```

装法一（插件市场）装的是同一个包、同样读 `XENON_BIN`，所以这条对两种装法都成立。

### 给模型的提示词

> 每次要声称「我改好了」之前，先调 `xenon_verify`，把要声称的 `file_changed` /
> `file_created` 传进去。返回 `contradicted` 或 `out_of_scope` 的条目不要写成已完成。

### 事后审计（零接入）

```bash
xenon audit-external ~/.dsh/sessions/<ws>/<id>/session.v4.jsonl.zstd --workspace <repo>
```

zstd 解压优先 Python 3.14 标准库，其次 `zstandard` 包，最后 `zstd` 可执行文件；
三个都没有时直接说怎么装，不会假装「它什么都没做」。

### 复核这些事实（换版本后两分钟）

```bash
python - <<'PY'
import json, struct
raw = open(r"D:\DeepSeek Harness\resources\app.asar", "rb").read()
_, header_size, _s1, json_size = struct.unpack("<4I", raw[:16])
header = json.loads(raw[16:16 + json_size].decode("utf-8"))
seen = []
def walk(node, prefix=""):
    for name, meta in node.get("files", {}).items():
        path = f"{prefix}{name}"
        if "files" in meta:
            walk(meta, path + "/")
        else:
            seen.append(path)
walk(header)
print("\n".join(sorted(p for p in seen if "dsh-mcp" in p or "plugin-market" in p))[:2000])
PY
```

---

## 边界（对所有 harness 成立）

- **沙箱不重叠**：DeepSeek Harness / Claude Code 的沙箱与审批比 Xenon 的 `process` 后端成熟。
  分工是「它们管关笼子，我们管算账」。
- **不接管它们的循环**：Xenon 不拦截工具执行，只在旁边核对。原生插件接管（S3）不承诺。
- **数据不出本机**：核对只读本地工作区与本地账本；报告只出路径与计数，不出文件正文与命令原文。
- **新接一个 agent 只是写一个 adapter**：一个记录读取器 + 一张 `ToolSemantics` 表；
  `tests/test_external_deepseek.py::test_every_adapter_keeps_the_same_contract` 会盯住这个契约。
  现有 `claude-code` / `codex` / `deepseek-harness`。
