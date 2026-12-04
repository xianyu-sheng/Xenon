# 失败写入的真实会话回放

同一批会话分别用主线 `33d547c`、上一版 PR `3ab2396` 和本次修复回放。写入按路径次数统计，一个补丁涉及两个路径就计两次。

| 适配器 | 会话数 | 主线 | 上一版 PR | 本次修复 | 本次 `dropped_failed` | 有过滤记录的会话数 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Claude Code | 12 | 848 | 835 | 835 | 13 | 7 |
| Codex | 59 | 905 | 904 | 860 | 45 | 6 |

外部回放脚本在 `ClaimBuilder.result()` 返回前读取 `dropped_failed`，并逐会话核对该值等于主线与修复版的 `sum(change.calls for change in changes)` 之差。

Codex 样本中，28 次补丁调用返回了纯文本校验错误，本次新增过滤 44 条路径记录。按 `call_id` 核对了 789 次明确成功的补丁调用，涉及的 860 条路径记录全部保留。

## 第三类未执行形态：审批门未完成

真实 rollout 里还有一类补丁没有落地，但不是校验失败：审批复核没在截止时间前完成，调用根本没有执行。

```text
The automatic permission approval review did not finish before its deadline.
Do not assume the action is unsafe based on the timeout alone. You may retry once,
or ask the user for guidance or explicit approval.
```

它不违反「未知 = 不失败」：这段文本本身就是「未执行」的明确通知，不是推测。识别同样只匹配**开头**（`re.match`），输出中间只是引用了这句话的成功调用仍然保留。

独立的第二批回放（50 份 rollout，21 份含补丁，与上表不同批）作为交叉验证：

| 类别 | 调用数 | 路径记录 |
| --- | ---: | ---: |
| 补丁校验失败（校验失败 / invalid hunk / 读取失败） | 13 | 22 |
| 审批门未完成（本次新增） | 6 | 22 |
| 明确成功（`Exit code: 0`） | 479 | 全部保留 |

修复前 637 条路径记录，修复后 593 条，共丢 44 条；21 个含补丁的会话在过滤前后都仍有声明，没有任何会话被清空。
