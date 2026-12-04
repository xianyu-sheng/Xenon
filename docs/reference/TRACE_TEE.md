# 留痕层（tee）

> 决策记录：[#496](https://github.com/xianyu-sheng/Xenon/issues/496)。
> 一句话：**LLM + harness = Agent；Xenon 站在 harness 旁边，把流过的操作原样抄一份，不替换执行层。**

## 为什么是「抄一份」而不是「替它执行」

| 方案 | 问题 |
|---|---|
| Xenon 当执行层 | bash/补丁的保真度是 harness 已经啃过的硬骨头；重写等于重新踩，还会把「更弱的 Claude Code」塞给用户 |
| harness 主动上报 | 上报是可以不做的动作，不做的理由永远有一堆 |
| **边界留痕（本文）** | 执行归 harness，记录归 Xenon；工具不变、能力不降 |

不变量：**记录必须是执行的副作用。**

## 两条通道，缺一不可

| 通道 | 来源 | 回答什么 |
|---|---|---|
| 调用记录 | harness 钩子（Pi：`tool_call` / `tool_result`，带 `parentToolCallId`） | 谁、何时、什么参数、调了什么、成功没有、嵌套关系 |
| 工作区观测 | Xenon 自己探（git） | 磁盘到底变了什么 |

调用边界看不到工具内部（`bash` 一次调用可能写十个文件），所以只能交叉验证：

| 调用记录 | 观测 | 判定 |
|---|---|---|
| 说改了 | 变了 | `consistent` |
| 说改了 | 没变 | `called_but_unchanged`——工具失败或声明夸大 |
| 没有调用 | 变了 | `changed_but_uncalled`——子进程、别人、或钩子漏了 |

## 用法

```bash
# 适配器把事件写进这个进程的标准输入（一行一个 JSON）
xenon record --session <session-id> [--trace-dir DIR]

# 交叉核对
xenon closure <session-id> --root <workspace> [--base <commit>] [--json]
```

`closure` 退出码：`0` 一致，`1` 不一致（可直接当循环条件用）。

事件格式：

```json
{"op": "start", "call_id": "...", "tool": "bash", "args": {"command": "ls"}, "parent_id": null}
{"op": "end",   "call_id": "...", "tool": "bash", "status": "ok", "observation": "..."}
{"op": "gap",   "reason": "xenon unreachable", "missed": 3}
```

## 三条不撒谎的规则

1. **按 `call_id` 幂等**：适配器重连后重发不会重复计数。
2. **只有 start 没有 end 是证据**：进程崩了要看得见，`orphans` 会把它列出来。
3. **`recording_gap` 是一等字段**：fail-open（不阻断原工具）不能悄悄退化成「什么都没记」。

另外几条实现细节，每一条都是被真实数据打出来的：

- **参数超过 2000 字符会截断**并记下原长度。截断会藏住路径，所以 `closure` 不把它算进
  「没有调用提到」：这些路径进 `possibly_in_truncated_args`，并报 `truncated_calls`。
  「没匹配上」和「没读全」是两件事。
- **路径先归一化再比较**。调用参数里常是绝对路径（`D:/repo/x.py`），git 报的是
  `x.py`；直接比会**把真改动说成没做**（一次会话里误报 3 条）。
- **账本读取器会静默跳过坏行**，所以 `closure` 自己数坏行，报 `unreadable`。
- **同一会话只允许一个 recorder**（会话级排他锁）。两个写者交错会丢行、写半行；
  输掉的窗口把原因写进 `trace-<session>.gaps.jsonl`，`closure` 并入 `gaps`。
  `xenon record` 在锁被占时退出码 **3**，适配器见此停止重试。

## Pi 适配器

`integrations/pi/xenon-trace/`，装法：

```bash
cp -r integrations/pi/xenon-trace ~/.pi/agent/extensions/   # 全局
# 或 .pi/extensions/                                         # 项目内
```

然后在 Pi 里 `/reload`。

录制器的解析顺序：环境变量 `XENON_BIN` → 同目录 `config.json` 的 `bin` → PATH 上的 `xenon`。
**PATH 上的 `xenon` 可能是旧的全局安装**（没有 `record`/`closure`），所以装到本机时最好写
一份 `config.json`：

```json
{"bin": "D:/Xenon/.venv/Scripts/xenon.exe", "traceDir": "~/.xenon/ledger"}
```

`XENON_TRACE_DIR` / `config.json` 的 `traceDir` 可省略（默认 `~/.xenon/ledger`）。

它**只观察、不阻断**：Xenon 不可达时工具照常执行，事件先缓冲，重连后先写一条
`gap` 再把缓冲补上；会话退出时仍未送出的部分也会记成 gap。热路径上只有一次管道写。

## 丢失必须被数出来（2026-12-03）

真实会话 225 次调用里 51 条只有开始、49 条只有结果，而 Pi 自己的日志证明工具都返回了。
受控复现（`docs/evidence/mcp-dogfood/2026-12-03-adapter-lost-events.md`）说明：
**`stdin.write` 是异步的，字节进管道就算「成功」**，录制品随后死掉时回调照常触发、
不抛错、缓冲为空——适配器这边毫无察觉。

所以适配器现在用账本自己当回执：

```text
missing = sentTotal - (recordedLines - baselineLines)
if missing > 0: 写 sidecar trace-<session>.gaps.jsonl
```

`xenon closure` 已经在读这个 sidecar，所以不需要新通道。报告说的是**数量**，
不是「哪几行」——这是这套机制能给出的最诚实的粒度。

## 已知限制：热重载

`/reload` 之后不要相信这一段的完整性。实测（2026-12-03，一段真实任务）：

```text
自 reload：调用 32 · 结果 32 · 孤儿 3 · 无来源 3 · gap 0
哈希链：seq 连续、无重复、无断点
```

链是好的，说明没有第二个 writer；但**事件没被送进来**（旧实例撞锁后清空缓冲）。
判据不是 `gaps=0`（洞可能没上报），而是**孤儿/无来源是否为 0**。
长会话请用 `--since-seq` 从干净点评估；要绝对干净就重启进程。

## 它证明什么、不证明什么

- 证明：这次会话调用了什么、参数是什么、成功没有；磁盘上的改动有没有对应的调用。
- 不证明：改动**对不对**、该不该这么做、以及 `bash` 内部到底写了哪些路径
  （只能靠参数文本匹配，报告里会写明 `write_capable_calls`）。
- 有写能力的调用存在时，`changed_but_uncalled` 不能反推「是谁写的」——它只说
  「没有一条调用记录能解释这次改动」。
