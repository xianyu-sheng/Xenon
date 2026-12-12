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

## 离线回放与采样开销

在仓库根目录执行 `xenon replay docs/evidence/pi-checkpoints/session.jsonl`。
事件 5 删除了事件 3 出现的函数，事件 7 再次添加。按声明编号关联变化，重叠时保留候选角色。
单独复制账本后可检查哈希链内部一致性，无法凭副本证明没有删去尾部。

沿用上面的临时安装，在 Linux 或 macOS 下比较同一 Pi 写入工具的两种采样方式。

```bash
cp docs/evidence/pi-checkpoints/{run,bench}.mjs "$lab/"
node "$lab/bench.mjs"
```

每种模式在会话启动后写同一个小文件 20 次，计时含工具及前后回调。
复用模式中途触发一次重载。脚本断言两次均记录 20 次变化、42 个事件且回放一致。
含会话启动、结束和回放，分别启动 43 和 4 次 Xenon。耗时受机器及文件大小影响。
