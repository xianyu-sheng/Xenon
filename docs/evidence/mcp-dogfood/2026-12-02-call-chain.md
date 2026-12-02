# 一次调用的因果链：从「翻 jsonl」到一行一张卡（#447）

日期：2026-12-02。

## 为什么做

账本里什么都有，但人们真正问的是：「这次 `edit` 为什么被 veto？」「这条 claim 凭什么算数？」
「之后还有谁引用过这条回执？」——今天只能人肉翻 jsonl。

#447 要求一条投影：**谁触发 → 看到什么 → 改了什么 → 算不算数 → 之后有没有人引用**。
数据全在账本里，缺的只是投影。

## 实现

`xenon/replay.py::tool_chain(events, *, tool, call_id, seq, limit)` —— 与 `timeline` / `metrics` / `why`
同一风格：纯折叠、零模型、零网络、只读。

```
$ xenon replay <ledger> --chain --tool edit
尝试    edit · 未执行 · seq 16
触发    ?
结果    被拒，未执行
决定    veto: read-only mode

尝试    edit · 未执行 · seq 22
触发    ?
结果    被拒，未执行
决定    veto: escalation needs an approver: no interactive terminal; re-run with --permission…
```

一次正常调用（测试里构造，四种形状各一条用例）：

```
调用    bash · c1 · seq N
触发    s1 · act
结果    ok
效应    观测 command / 声明 command
裁决    v0 satisfied: receipt status ok
被引用  claim_resolved claim-1 → bound
```

## 三个在做的时候才发现的判断

1. **回执的身份是嵌套的**：`tool_started` 的 `call_id` 在顶层，`tool_receipt` 的在
   `payload.receipt.call_id` 里。第一版只读顶层，于是每一次调用都被报成「没有回执」——
   在真实账本上一跑就露馅。**这是「用真数据跑一次」才抓得到的错**，单测按自己的假设造数据不会发现。
2. **被 veto 的调用根本不会 `tool_started`**：策略在派发前就拒了，所以账本里只有
   `policy_decision`。只统计「开始过的调用」会把 veto 完全漏掉——而 veto 恰恰是最需要回答的那类问题。
   现在把它渲染成 **「尝试 · 未执行」**，没有 `call_id`（因为确实没有）。
3. **没有回执 = `unknown`**，不是失败也不是成功。中断的调用可能跑过、也可能没跑；
   报告必须这么说，这是 `TOOL_INTERRUPTED` 存在的原因。

## 边界

- 只加 CLI 投影（`replay --chain`），**没有新增 REPL 命令组**——表面预算 `repl_command_groups=18`
  不动；投影本身是纯函数，dashboard 想用直接调 `tool_chain`。
- 不做图形时间轴（那是 dashboard 的事），不引入新的证据层级。
- `--tool` 只按名字精确匹配；子串匹配会让人以为「看到了全部」。

## 验收对照

| 验收项 | 结果 |
|---|---|
| `xenon replay <ledger> --tool bash`（等价：`--chain --tool`）输出完整因果链 | ✅ 真实账本验证 |
| `--tool` 列出该工具本轮全部调用，标明哪次被 veto / 记成 debt | ✅ veto 以「尝试·未执行」单列；debt 走 `decisions`（`debt_opened`） |
| 中断显示 `unknown`，用例锁住「不得显示为成功」 | ✅ `test_an_interrupted_call_with_a_reason_is_still_unknown` |
| 四个用例：正常 / veto / 中断 / 被 claim 复用 | ✅ `tests/test_replay_chain.py`（7 条） |
| `ruff` 干净、`pytest -m "not live"` 无新增失败 | ✅ |
