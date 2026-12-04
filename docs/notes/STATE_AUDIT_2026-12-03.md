# 状态审计（2026-12-03）

不动代码，只量。所有数字来自本机实跑，命令写在每节末尾。

## 一、盘子有多大

| 项 | 实测 |
|---|---|
| `xenon/` | 250 个模块 · 98,291 行 |
| `tests/` | 335 个文件 · 88,234 行 · **4693 passed / 63 skipped** |
| 覆盖率 | 82.02% |
| 文档 | 145 篇 markdown（守卫扫描 147 份，含根目录） |
| 提交 | 近 7 天 64 · 近 30 天 145 |
| main | `cdadb62` · CI 最近 4 次全绿（约 3 分钟） |
| 开着的 PR / issue | **0 / 22** |

守卫：`broad-except`（core 99 全有理由 · elsewhere 155/155 沉默）· `direction`
（mcp 5/5 · core 8/8 · repl 18/18 · docs 11/11）· `docs_refs` 全绿。

## 二、三块真正在跑的东西

### 1. 留痕层（tee，`#496`）

本会话的 trace 是**活的**：`trace-01a230bf….jsonl`，450 个事件，hash 链
连续、`seq` 无重复无缺号、单写者。**链的正确性没问题。**

但**配对丢了大约五分之一**：

```text
记录到的调用 225 次：212 bash / 7 edit / 3 read / 3 write
只有开始没有结果  51 次
只有结果没有开始  49 次
```

把这些 id 拿去比对 **Pi 自己的会话日志**（3 天、1429 次 toolCall）：

- 51 个「孤儿开始」里，**51 个 Pi 都有对应结果**；
- 49 个「无来源结果」里，**49 个 Pi 都有对应调用**。

结论：**不是工具没返回，是事件没送进来。**「记录必须是执行的副作用」这条不变量
在当前适配器上**没有兑现**。

读 `integrations/pi/xenon-trace/index.js` 找到三个**未定义标识符**（grep 实证，
文件与已安装副本逐字节相同）：

| 位置 | 用了什么 | 后果 |
|---|---|---|
| `proc.on("exit")` ×2、stdin error、`flush()` 三个分支 | `scheduleFlush()` | 重连路径抛 `ReferenceError` |
| `flush()` 声明 gap | `sendRaw(...)` | **「补一条 gap」这条路径根本没实现** |
| `session_shutdown` ×2 | `misses` | 关会话时抛错 |

也就是说：`fail-open` 实现了，**`fail-open 但必须留 gap` 只写在注释里**。这正是
`#496` 明令禁止的「靠沉默撒谎」。

> 未确认：这 100 次丢失**是否**全部由上面三个名字导致。丢失的形状（相邻三条
> `tool_started` 只回一条 `tool_receipt`）更像并发调用边界，需要一次受控复现才能定因。
> 按项目纪律：先记证据 + 开 issue，不动手猜。

### 2. 外部审计（`audit-external`）

用全局 `AGENTS.md` 里的命令审本场，得到：

```text
日志声明改动 63 个文件 · 命令 1174 条
工作区实测相对基线变动 7 个文件
已获佐证 3 · 无法核验 60 · 冲突 0
```

三层问题叠在一起：

1. **会话 cwd 是 `D:\`，审计工作区是 `D:\Xenon`** → 所有相对路径一律「无法核验」
   （`#462` 早就记了）。
2. 那 60 条的**理由文案是错的**：每条都写「日志里有 66 次不可见的嵌套调用…」，
   而真正原因是第 1 条。`#481` 的 `blind_calls` 免责声明覆盖了别的病因，
   读的人会去查 codemode，而问题在 cwd。
3. 跨多天的会话 + 当轮基线（`--base 12ef714`）→ 之前几轮已提交的改动全落进
   「无法核验」。工具没有「这条声明发生在基线之前」这个判定。

### 3. 交叉核对（`closure`）

```text
会话 01a230bf… · 267 次调用 · 判定：不一致
未收尾 50 · 无来源 48
说改了没变 10   ← 全部是假指控
```

「说改了没变」的 10 条里包括 `xenon/trace.py`；而这个文件最后一次改动是
`2a7df99`（`#503`），**是基线 `12ef714` 的祖先**——改动早在 main 里：

```console
$ git log --format="%h %s" -1 12ef714 -- xenon/trace.py
2a7df99 fix(trace): JSON 报告补上截断字段
$ git merge-base --is-ancestor 2a7df99 12ef714 && echo ancestor
ancestor
```

`called_but_unchanged` 是这套工具里**语气最重**的判定（「你声称改了，其实没改」），
而它现在会在「改早于基线」时开火。**这是自信的错**，也正是本项目一直在清的那一类。

## 三、根因归一

`closure` 和 `audit-external` 是同一个缺陷的两张脸：

> **拿「相对基线的 diff」去核对一条没有时间范围的声明。**

一条声明有时间（`ts`），git 也有时间（`git log --since`），两者都没用上。
判定应该变成三档而不是两档：

1. 基线之后有 diff → 已佐证；
2. 基线之后无 diff、但该路径**有晚于声明时刻的提交** → 已落地（被提交了），不是冲突；
3. 两者都没有 → 才轮到 `called_but_unchanged` / 冲突。

这条判据只用 git + 已记录的 `ts`，确定性、零 LLM，属于「记和查」的范围内，
不越界到判断或驱动。

## 四、目标（一句话）

**Xenon 是 harness 旁边的留痕与核验层：记录必须是执行的副作用，核验必须能指出
「agent 自己算不出来的那条事实」，且宁可说「无法核验」，不许自信地说错。**

对照这句话，当前状态：

| 能力 | 状态 |
|---|---|
| 记录（tee） | 链正确，**配对丢 20%**，gap 路径未实现 → 不达标 |
| 核验（closure / audit） | 会给出**可证的假指控** → 不达标 |
| 观测（stats / prometheus） | 已落地，三条「不猜」规则各有测试 → 达标 |
| MCP 对外 5 工具 | 已修 `base=HEAD` 空转等 4 个真缺陷 → 达标 |
| 执行层（Harness 内核） | 98k 行、4693 测试、CI 绿 → 达标但**不是当前重点** |

## 复现命令

```console
$ .venv/Scripts/xenon.exe audit-external ~/.pi/agent/sessions/--D----/<session>.jsonl \
    --workspace . --base 12ef714 --agent pi
$ .venv/Scripts/xenon.exe closure 01a230bf-acb7-7625-8f89-865e4f575a47 --root . --base 12ef714
$ git log --format="%h %s" -1 12ef714 -- xenon/trace.py
```
