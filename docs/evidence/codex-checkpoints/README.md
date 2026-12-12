# Codex MCP · 谁在第几步改了什么？

任务是保留 `calc.py` 的 `add`，再加入 `multiply` 和 `double`。
第 3 步增加了 `double`，但之前出现过的 `multiply` 消失了。第 5 步又把它补回。
只看最终文件会错过中间的缺口。

![任务目标、五次编辑与交付检查](demo.zh-CN.gif)

[中文回放](demo.zh-CN.gif) · [English replay](demo.gif) · [本次事件链 JSONL](session.jsonl)

Codex App Server 通过同一条 stdio 连接调用六次 `xenon_verify`。
[演示脚本](run.py) 负责写入示例文件，并为每次写入上报角色和调用编号。
Writer 与 Editor 是脚本里的角色名，没有调用模型。下表中的文字增删来自 Xenon 对文件的独立采样。
GIF 按实际顺序回放这份账本，缩短或延长了画面停留时间。

| 调用 ID | 报告的角色 | 文件变化 | 跟踪文字的净变化 |
|---|---|---|---|
| 起点 | 未提供 | 记录初始内容 | 已有 `def add(` |
| edit-1 | Writer | 修改 | + `def multiply(` |
| edit-2 | Writer | 修改 | 无 |
| edit-3 | Editor | 修改 | − `def multiply(`，+ `def double(` |
| edit-4 | Editor | 修改 | 无 |
| edit-5 | Writer | 修改 | + `def multiply(` |

核对的三个前缀都出现在最终文件里。没有运行功能测试，`answer_verified` 仍为 false。

## 复现

在 main 分支仓库根目录安装 `python -m pip install -e .`，准备好 Codex CLI，然后运行

```bash
python docs/evidence/codex-checkpoints/run.py --ledger my-session.jsonl
```

脚本使用临时 CODEX_HOME、临时目录和只读 Xenon 服务，不修改日常 Codex 配置。
实测 Codex CLI 0.172.0-alpha.2。App Server 的工具调用接口仍属实验功能。
Codex 自身可能尝试连接其服务，Xenon 的文字检查不调用模型。工具发现和调用不需要提交模型任务。

省略 `--ledger` 时只展示结果。指定该选项时脚本会在结束后导出事件，已有文件不会被覆盖。
每次运行都新建 Codex App Server 和 Xenon 子进程，并检查工具是否包含 `operation` 字段。
更新 Xenon 后，先结束现有检查点并保留事件，再重启对应连接。使用下方持久化模式时可以沿用原 ID。默认内存模式重启后需重新建立起点。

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
{
  "checkpoint": "observe",
  "checkpoint_id": "<start 返回的 ID>",
  "claims": [{"target": "calc.py", "expected_text": "def multiply("}],
  "operation": {"reported_actor": "Writer", "tool": "write_text", "call_id": "edit-1"}
}
```

## 读懂时间线

- `observe` 和 `finish` 接受可选的 `operation`。三个字段均由调用方报告，缺失整组时记录为 null。
  同一会话内同一角色不能重复使用调用 ID。采样间若有其他人操作，无法仅凭哈希链确定责任人。
- `event.payload.changes` 按文件汇总创建、删除、修改。每项的 `text_changes` 按从零开始的
  `claim_index` 对应原始声明，给出 add 或 delete 及非重叠匹配次数的净变化。
  例如两次出现变成一次，会记一次 delete。先删除后恢复且中间没有采样，无法追溯。
  `finish` 返回 `timeline`，包含起点之后的每次采样，即使没有净变化。
- 返回的 `event` 含序号、时间、相对路径、文件与目标文字的 SHA-256、存在状态和前序哈希。
  调用方如需事后复核，应按顺序保留每个事件。默认使用内存 Ledger，finish 释放记录。指定 `--ledger-dir` 时账本落盘并可续接。
  序号 1 是起点。哈希链用于校验已留存事件间的一致性，无法证明采样之间没有编辑，也无法单独证明作者身份。
- `present_at_start` 和 `present_now` 表示两个时间点的精确 UTF-8 子串匹配。
  `newly_present` 仅在起点缺失且当前存在时成立。无论声明是谁提出的，`answer_verified` 和 `behavior_verified` 均为 false。
  注释也能包含子串。不能据此判定函数已实现、需求已取消或编辑者是谁。
- 手动模式需要主动采样。起点晚于实际任务开始时，结论只覆盖首次采样以来的状态。
  一次请求中同一文件只读一次，多文件没有原子快照保证。遗漏的编辑保留为未知。
- 内存模式每个进程同时最多 8 个任务，每个任务最多 64 次采样（含起点和结束），每次最多 16 条声明。
  目标为工作区相对路径，普通 UTF-8 文件上限 2 MiB。缺失文件标记为 missing，读取错误返回失败。
  两次请求之间可以创建文件。此模式不接受 base、kind 或 commands。
- 省略检查点参数时沿用 Git 路径核验。对已经结束的会话无法补拍任务起点，请使用明确的 Git 基线。

## 续接、自动记录与 Python 符号比较

给上面的 mcp-serve 命令追加 `--ledger-dir /absolute/path/to/evidence` 启用持久化。
服务端在该目录下按工作区和任务 ID 隔离账本，追加前会加锁并检查已有哈希链。重启后沿用工作区、
账本目录和 ID 即可续接。执行 `{"checkpoint":"replay","checkpoint_id":"<ID>"}` 只读回放，
包括 finish 后的任务。每个持久化任务最多 512 次采样。

跟踪文字时，`match_locations` 补充变化前后的起始行号（从 1 开始，最多保留前 32 处）。
需要排除注释和字符串里的同名文本时，用 Python 声明替代文字声明，也可以在同一次请求里分别指定。

```json
{"checkpoint":"start","claims":[{"target":"calc.py","python_symbol":"Calculator.multiply"}]}
```

`symbol_changes` 比较模块或指定类直接包含的函数、异步函数及类，返回增删改、定义所在行范围与 AST 哈希。
解析时不导入用户代码。语法暂时无效时返回 unknown，不推断删除。动态赋值、条件内定义、继承与运行时行为不在范围内。
建议跨重启保持 Python 小版本一致，避免 AST 表示差异。

[Pi 扩展](../../../integrations/pi/xenon-checkpoints/) 自动调用 before 和 after，其他平台也可用同一协议。
前后请求都要发送相同的 claims、checkpoint_id、operation，after 可附加 outcome（ok、failed 或 unknown）。
[双角色实测](../pi-checkpoints/) 展示了两个角色复用同一编号时如何追踪变化。
