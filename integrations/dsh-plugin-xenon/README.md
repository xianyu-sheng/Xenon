# dsh-plugin-xenon

把 Xenon 接进 [DeepSeek Harness](https://deepseek.com)：装一次，模型就有五个核对工具（四个只读审计 + `xenon_run_task` 被封成只读）。

```
mcp__xenon__xenon_verify          我改了这些文件——算数吗？
mcp__xenon__xenon_evidence        把这一轮账本读回来
mcp__xenon__xenon_blocking_reason 为什么没交付、下一步做什么
mcp__xenon__xenon_audit           审计别人的会话日志
mcp__xenon__xenon_run_task        把一个任务交给 Xenon 内核跑（被封只读）
```

## 它做了什么（以及没做什么）

这个包**没有运行时代码**（`lib/index.js` 就一行 `export {}`）。它的全部内容是
`cordis.patch.yml` 里的一行配置：把 `xenon mcp-serve` 注册成 DSH 的 MCP server。

这样做的理由：DSH 的沙箱（`workspace-write` + Windows ACL）、审批策略、上下文压缩都比我们成熟，
**Xenon 不需要接管它的循环**，只需要在它声称「做完了」的时候能用自己探测到的事实回答一句「算不算数」。
没有运行时代码，也就没有「跟随上游版本升级」的负担。

## 装

### 方式一：插件市场（一次点击）

1. Plugins → More（Experimental plugins）→ 打开 **Custom plugin markets**；
2. Discover → **Add index source**，填：
   `https://raw.githubusercontent.com/xianyu-sheng/Xenon/main/integrations/dsh-market/index.json`
3. 搜 `xenon` → **Install**。

### 方式二：手动加一行（不依赖市场）

在 `~/.dsh/profiles/desktop/cordis.patch.yml` 末尾加：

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

然后重启 DSH。两个环境变量都可选：`XENON_WORKSPACE`（要审计的工作区，默认当前目录）、
`XENON_BIN`（覆盖启动命令，写 `xenon`/`xenon.exe` 的绝对路径）。

> **Windows 零配置**：默认走 `python -m xenon`，绕开「pip 的 Scripts 目录不在持久化 PATH、
> Electron 只读持久化环境变量」这个坑，不需要你手动设 `XENON_BIN`。POSIX 默认 `xenon`。

## 验证接上了

DSH 里问一句「你有哪些 MCP 工具」应该看到 `mcp__xenon__xenon_verify`。
或者在会话里让它做一件事，然后看它是否在声称之前调了 `xenon_verify`。

给模型的提示词（放进 `~/.dsh/AGENTS.md` 或对应 profile 的指令位）：

> 每次要声称「我改好了」之前，先调用 `xenon_verify`，把你要声称的 `file_changed` /
> `file_created` 传进去。返回 `contradicted` 或 `out_of_scope` 的条目不要写成已完成。

## 边界

- **只读**：五个工具都不写文件、不跑命令（`xenon_run_task` 在 `--permission read-only` 下也被封只读）；`--permission read-only` 就够。
- **不替代 DSH 的循环**：Xenon 不接管工具执行，只在旁边核对。
- **数据不出本机**：`xenon_verify` 只探测本地工作区；`xenon_evidence` 只读本地账本。
