# Codex MCP · 连续五次编辑的内容检查点

在同一条 stdio 连接中，Codex App Server 调用 `xenon_verify` 六次。第一次读取编辑前的文件，
随后由[演示脚本](run.py)每次写入一个版本并请求采样。脚本没有启动模型回合。
[演示 GIF](demo.gif) 逐行呈现一次实测输出，时间经过调整。每次执行的事件时间戳、任务 ID 和哈希都会变化。

## 复现

在开发分支仓库根目录安装 `python -m pip install -e .`，准备好 Codex CLI，然后运行

```bash
python docs/evidence/codex-checkpoints/run.py
```

脚本使用临时 CODEX_HOME、临时目录和只读 Xenon 服务，不修改日常 Codex 配置。
实测 Codex CLI 0.172.0-alpha.2。App Server 的工具调用接口仍属实验功能。
Codex 自身可能尝试连接其服务，Xenon 的文字检查不调用模型。工具发现和调用不需要提交模型任务。

| 检查对象 | 编辑前 | 编辑 1–2 | 编辑 3–5 | 可得出的结论 |
|---|---|---|---|---|
| `def add(` | 有 | 有 | 有 | 起点已存在 |
| `def multiply(` | 无 | 有 | 无 | 曾观察到，结束时已消失 |
| `def double(` | 无 | 无 | 有 | 相对于起点，结束时新增 |

## 接入你的仓库

在 Codex CLI 使用的配置环境里注册一次，替换仓库和 Python 路径。普通注册会修改该配置环境。
已打开的聊天未必支持热加载。可通过 `codex mcp get xenon` 检查配置，再用新会话检查实际工具发现结果。

```bash
codex mcp add xenon -- /absolute/path/to/python -m xenon mcp-serve --workspace /absolute/path/to/repo --permission read-only
```

**编辑前**在该连接调用 `xenon_verify`，为已知目标记录实际工作区起点，包含未提交内容。

```json
{"checkpoint":"start","claims":[{"target":"calc.py","expected_text":"def multiply("}]}
```

**编辑后**重复相同的声明及顺序，传回服务签发的 ID。最后一次将 `observe` 改成 `finish`。

```json
{"checkpoint":"observe","checkpoint_id":"<start 返回的 ID>","claims":[{"target":"calc.py","expected_text":"def multiply("}]}
```

- 返回的 `event` 含序号、时间、相对路径、文件与目标文字的 SHA-256、存在状态和前序哈希。
  调用方如需事后复核，应按顺序保留每个事件。服务使用内存 Ledger，finish 释放记录，重启后不能续接。
  序号 1 是起点。哈希链用于校验已留存事件间的一致性，无法证明采样之间没有编辑，也无法单独证明作者身份。
- `present_at_start` 和 `present_now` 表示两个时间点的精确 UTF-8 子串匹配。
  `newly_present` 仅在起点缺失且当前存在时成立。无论声明是谁提出的，`answer_verified` 和 `behavior_verified` 均为 false。
  注释也能包含子串。不能据此判定函数已实现、需求已取消或编辑者是谁。
- 这条路径需要主动采样。起点晚于实际任务开始时，结论只覆盖首次采样以来的状态。
  一次请求中同一文件只读一次，多文件没有原子快照保证。遗漏的编辑保留为未知。
- 每个进程同时最多 8 个任务，每个任务最多 64 次采样（含起点和结束），每次最多 16 条声明。
  目标为工作区相对路径，普通 UTF-8 文件上限 2 MiB。缺失文件标记为 missing，读取错误返回失败。
  两次请求之间可以创建文件。此模式不接受 base、kind 或 commands。
- 省略检查点参数时沿用 Git 路径核验。对已经结束的会话无法补拍任务起点，请使用明确的 Git 基线。
