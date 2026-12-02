# `base=HEAD` 时判定是空转的，但返回体看不出来

日期：2026-12-02。发现于对 MCP server 的可用性实测，修复随本文件同批。

## 现象（实测）

同一份**已提交**的改动，四种传法给出四种「真相」：

```text
不传 base      contradicted  「不在未提交改动里（可能已经提交）——传 base 再核一次」  ← 可行动
base=HEAD      contradicted  「日志声称改过，工作区没有对应改动」                    ← 断言，且是错的
base=auto      contradicted  「日志声称改过，工作区没有对应改动」                    ← 同上
base=HEAD~1    partial       「工作区确有改动（xenon/observability.py）」            ← 正确
```

`base` 是「工作从哪个 commit 开始」，传 `HEAD` 等于问「HEAD 之后改了什么」——
而改动已经在 HEAD 里，所以比较集合天然为空。`auto` 在「先提交、后启动服务」时
解析到的也是 HEAD，同样空转。

后果不是「答案不精确」，是**答案方向错了**：它说「工作区没有这个改动」，
而工作区（HEAD）恰恰包含这个改动。而且返回体把 `base` 原样回显成 `"HEAD"`，
调用方没有 SHA 可比，**看不出这一次检查什么都没看**。

## 为什么值得单独修

这不是措辞问题，是**分母问题**：判定词没错（`contradicted` 的协议定义是
「可核验且工作区不支持」），错的是「这次核验的范围为空」没有被说出来。
一个 agent 拿着这个答案去「继续优化」，会去重做已经完成的工作。

## 修法

- `GitWorktreeProbe.resolve(ref)`：把 base 解析成完整 SHA（解析不了返回空）。
- 返回体新增 `base_commit`、`base_equals_head`、`base_note`；
- `base_equals_head` 且判定为 `contradicted`/`partial` 时，`answer` 改成
  「只比较了未提交改动，已提交的不在范围内，这不足以说明声明为假」；
- `how_to_fix` 只在可能被读成「否认」时出现（`matched` 不打扰）；
- `notes` **总是**记录 `base_equals_head`，因为范围事实与判定无关。

## 顺带确认的三种情况

| 输入 | 行为 |
|---|---|
| `base=<不存在的 ref>` | `unverified` + `base_note: 无法解析成一个提交`（不猜、不判） |
| `base=HEAD` + 未提交改动 | 正常判 `matched`，`how_to_fix` 为空，`notes` 仍说明范围 |
| `base=HEAD~1` | `base_equals_head: false`，正常核已提交改动 |

## 教训

**「看不见」有两种：没有基线，和基线选在了一个让比较为空的位置。**
前者早有 `baseline_missing`，后者没有名字，于是被当成了一次完整的核验。
名字就是这次加的 `base_equals_head`。
