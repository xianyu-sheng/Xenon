# Pi 自动内容检查点

Pi 的 `tool_call` 和 `tool_result` 回调分别触发一次 `xenon_verify`。
适合多个角色在同一工作区里改同一个文件。只记录预先声明的目标，工具参数与结果正文不会交给这条检查点链。

[查看 Writer 和 Editor 的三次写入及完整账本](../../../docs/evidence/pi-checkpoints/)

## 安装

在 Xenon 仓库根目录运行 `python -m pip install -e .`。复制整个 `xenon-checkpoints` 文件夹到
`~/.pi/agent/extensions/`。也可在仓库根目录用 `pi -e ./integrations/pi/xenon-checkpoints/index.js` 加载。
让 `xenon` 在 PATH 上可用，或者设置 `XENON_BIN` 指向可执行文件。

在工作区外准备一个 JSON 配置文件，例如 `/home/me/worker.json`，替换其中的绝对路径。

```json
{
  "workspace": "/home/me/project",
  "ledgerDir": "/home/me/xenon-evidence",
  "actor": "Writer",
  "claims": [
    {"target": "calc.py", "python_symbol": "Calculator.multiply"},
    {"target": "README.md", "expected_text": "multiply"}
  ]
}
```

启动 Pi 前设置 `XENON_CHECKPOINT_CONFIG` 为该文件路径。工作目录须为配置的工作区根目录。
扩展默认关闭。首次打开时自动记录起点，并显示 checkpoint ID。相同 Pi session 重开时从
`ledgerDir/pi-sessions/` 的本地索引恢复。更换任务请使用新的 Pi session。

要加入同一个任务，请把首个角色得到的 ID 作为 `checkpointId` 写入另一个角色的配置副本，
其余路径和声明保持相同，使用不同的 `actor` 或环境变量 `XENON_ACTOR`。
每个角色的调用 ID 应当唯一。角色和工具结果由调用方提供，不具备身份认证效力。

## 读取与结束

协调者用相同的目录启动 MCP 服务。扩展自身会自动启动服务，普通 Pi 用户无需单独启动。

```bash
xenon mcp-serve --workspace /home/me/project --ledger-dir /home/me/xenon-evidence --permission read-only
```

向 `xenon_verify` 发送以下参数，可随时只读回放。服务校验工作区标识、账本哈希链及已有锚点，不会读取当前目标文件。

```json
{"checkpoint":"replay","checkpoint_id":"<任务 ID>"}
```

- `timeline` 按时间列出相邻采样之间的变化。`operation` 是触发本次采样的调用信息。
  `interval_operations` 列出采样区间内的调用。刚进入 before 的工具还没有执行。
  `overlap=true` 时，禁止把这一段变化单独归给最后返回的角色。
- `pending` 显示有开始但没有结果的调用。核实工具已停止、结果缺失时，
  用原始 claims 和 operation 发送 `checkpoint="after"`、`outcome="unknown"` 重新采样。
  这次采样的时间是补记时间，无法补回未观察到的中间编辑。
- 所有参与者结束后，由协调者携带原 claims、checkpoint_id 和 `checkpoint="finish"` 收尾。
  若仍有 pending，服务拒绝结束。关闭 Pi 不会替其他角色结束任务。结束后仍可 replay。

## 开销与边界

- 回调等待采样完成，每个回调新启一个只读 Xenon 子进程。已安装的 MCP 更新会在下次调用生效；
  更新扩展本身需要 Pi 重新加载。每次启动和落盘都有延迟。超时为 15 秒，出错时提示缺口并放行原工具。
  如需异步记录调用与回执，可单独使用 `xenon-trace`。
- 一个任务最多 512 个持久化采样，起点和结束各占一次，工具调用通常占两次。
  开始新调用时会为未结束的调用预留结果位置。目录应由可信的本机用户管理，建议放在工作区外。
- 同一文件多次改动可能在两个回调之间相互抵消。并发时记录各次采样的净变化。
  其他进程也可以改文件。日志只证明观察到的状态，不能证明没有其他编辑者。

## 可选进程复用

默认保持每次启动。在配置里加 `"reloadFile": "/absolute/path/to/revision"` 可复用同一会话的
MCP 子进程，空闲 10 秒或会话关闭后退出。该文件须事先存在，可以指向更新时会变化的文件，
或由安装脚本在更新 Xenon 后执行 `touch /absolute/path/to/revision`。
扩展在下次回调前检查修改时间，发生变化时重新启动服务。无自动下载。连接中断不会盲目重试写入。
[复现实验](../../../docs/evidence/pi-checkpoints/)
