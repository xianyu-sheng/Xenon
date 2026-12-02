# 原因码：客户端要能「按类型处理」，而不是读散文

日期：2026-12-01。计划 A2。这是**先制造场景再动手**的那一条。

---

## 观察：read-only 下真撞一次墙

通过 MCP 调 `xenon_run_task`，目标需要写文件，`permission: "read-only"`：

```json
{
  "phase": "blocked",
  "blocking": {
    "reason": "escalation needs an approver: no interactive terminal; re-run with --permission bypass or from a TTY（范围：edit）",
    "facts": [ …4 条，全是句子… ],
    "next_step": "这一轮是被权限边界拒的，不是工具坏了：…"
  }
}
```

`blocking` 已经有内容（那是 #478 的成果），但对**程序**仍然是不可用的：

- 英文句子 + 中文括号（`（范围：edit）`），换一次措辞就解析失败；
- 四种完全不同的处置（要人、要权限、要拆任务、通道坏了）用同一句「reason」表达；
- 客户端只能把整句转述给用户，或者什么都不做。

## 修法：在知道原因的地方写码，不在事后解析句子

`PolicyDecision` 增加 `cause`，由**产生决定的代码**填写：

| 位置 | 情形 | `cause` |
|---|---|---|
| `policies._deny` 默认 | 权限模式拒绝 | `permission_denied` |
| scoped 模式下写文件 | 需要有人批准，但没人可问 | `needs_approver` |
| `policies._approval` | 明确发起了审批请求 | `needs_approver` |
| 运行时 · 没有 TTY 的升级请求 | 同上 | `needs_approver` |
| 运行时 · token 预算耗尽 | — | `budget_exhausted` |
| 运行时 · 等用户回答 / 计划不合格 | — | `needs_user_input` / `plan_invalid` |
| 模型调用崩溃 | 复用 #477 的分类 | `failure.kind`（如 `llm`） |

码跟着事件走：`POLICY_DECISION` 与 `BLOCKED` 转移都带 `cause`；`replay.why()` 新增
`code` 字段（`blocking.code` 在 MCP 返回体里）。**旧账本没有这个字段 → `unknown`**，
不从句子里猜。

## 实测（同一台机器、同样的参数）

```text
修前: phase=blocked  code=<字段不存在>   reason="escalation needs an approver: …（范围：edit）"
修后: phase=blocked  code=needs_approver reason="escalation needs an approver: …（范围：edit）"
```

`reason` 一个字没改——句子本来就是给人读的，现在多了一个给程序读的。

## 过程中撞到的两个真实细节

1. **第一次跑出来是 `unknown`。** 因为真正的 veto 事件是在 `policy.check()` 之后、由
   `_append(POLICY_DECISION, …)` 记录的，不在我以为的 `_refuse_and_continue` 里。
   我把码加在了后者，于是账本里那一行仍然没有 `cause`。
   **教训：码要写在产生决定的地方，而不是写在「我以为它经过的地方」。**
2. **`_block_code` 一开始取「第一条有原因的事实」，结果取到了前面的 read-only 拒绝。**
   一轮里可能先被 `read-only` 拒、再被「没人批准」拒，真正终结这轮的是**最后**一条。
   改成取最后一条后，`code=needs_approver` 才和 `reason` 对上。

## 为什么码是封闭集合

`BLOCK_CODES` 是元组常量，测试逐字比较它。新增一个原因必须同时改这个元组——否则
客户端会开始收到它没处理过的码，而那就是「看似可用、其实不可用」的接口。
