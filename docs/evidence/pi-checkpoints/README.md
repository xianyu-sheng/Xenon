# 两个 Pi 角色修改同一个 Python 函数

[安装扩展](../../../integrations/pi/xenon-checkpoints/) · [实测账本](session.jsonl) · [复现脚本](run.mjs)

这组实验固定检查 `calc.py` 中的顶层函数 `multiply`，故意让两个角色都使用 `call-1`。
脚本通过 Pi 0.73.1 的扩展加载器和 ExtensionRunner 发出前后事件，实际执行 Pi 的 write 工具。
Xenon 的扩展在每个回调中启动新的 MCP 进程。没有模型回合，角色名由脚本配置。

| 事件序号 | 报告的角色 | 调用编号 | 文件内容变化 | Python 符号结论 |
|---|---|---|---|---|
| 1 | — | — | 起点，文件不存在 | 无 |
| 2–3 | Writer | call-1 | 写入函数 | add |
| 4–5 | Editor | call-1 | 把函数变成注释 | delete |
| 6–7 | Writer | call-2 | 恢复函数 | add |
| 8 | — | — | 完成采样 | 存在 |

再次启动 MCP 进程，用 ID 回放。脚本逐项比较回放与结束响应，确认全部 8 个事件一致。
实测账本的最终哈希为 `15ced342f35f8b0dc8de004f083fc49fa2e06d65c101b74d1c3f969777be9864`。
重复实验会产生不同的任务 ID、时间及哈希。此例验证结构变化，不证明乘法实现正确。

## 在仓库根目录复现

需要 Node.js 22+、npm、可用的 `xenon` 命令。示例把 Pi 安装在临时目录里。

```bash
python -m pip install -e .
lab=$(mktemp -d)
npm install --prefix "$lab" --ignore-scripts @mariozechner/pi-coding-agent@0.73.1
cp docs/evidence/pi-checkpoints/run.mjs "$lab/run.mjs"
node "$lab/run.mjs"
```

输出包含临时工作区和账本所在目录，供复核。无需 Pi 账号或 API Key。
