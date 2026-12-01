# 首装 → 第一次「真模型」交付（2026-12-01）

环境：Windows 11 · Git-Bash · 干净 venv（Python 3.12.4）· wheel 由 `uv build` 从 main 构建
模型：`deepseek/deepseek-v4-pro`（`DEEPSEEK_API_KEY`）
权限：`--permission bypass`（headless 没有审批通道，见 `2026-12-01-clean-install.md`）

> 前提说明：这台机器上 `~/.xenon/credentials.yaml` 已配置。**凭证配置本身没有计入这段耗时**——
> 新用户第一次跑 `xenon` 的引导流程是另一件事，本轮没测。

## 任务

工作区是一个 `add()` 已正确、但缺 `sub()` 的小仓库（`git init` + 一次 baseline commit）：

```
给 calc/add.py 增加一个 sub(a, b) 函数，只做减法；再补一个 tests/test_add.py 里的测试用例
证明它返回 a-b，然后运行 pytest 确认全部通过
```

## 结果

```
$ xenon exec "…" -m deepseek/deepseek-v4-pro --workspace . --permission bypass
11:45:50  POST https://api.deepseek.com/v1/chat/completions 200
11:46:30  [Tracker] apply_patch -> 成功          # add(sub)
11:46:34  [exec_read] 读取 tests/test_add.py
11:46:41  [Tracker] apply_patch -> 成功          # 补测试
11:46:45  [Tracker] test -> 成功: 2 passed in 0.01s
11:46:45  finalized evidence=verified sha=8182c91 gaps=0

$ git log --oneline -1
8182c91 xenon: 给 calc/add.py 增加一个 sub(a, b) 函数，只做减法；再补一个 tests/test_add.py 里的测试用例…

$ git show --stat --oneline HEAD
 calc/add.py       | 4 ++++
 tests/test_add.py | 6 +++++-
 2 files changed, 9 insertions(+), 1 deletion(-)
```

**76 秒**（4 个模型回合、7 次工具调用），产出一次真实提交，`evidence=verified`。

```
$ xenon metrics <ledger>
events 116 · model calls 8 · tokens 27728 · tool calls 7 · steps 5 · audit rounds 2
final phase finalized (finalized) · accepted True · evidence verified
```

```
$ xenon replay <ledger> --why
结论      已交付 · evidence=verified · phase=finalized
决定性事实 无（没有失败回执、被拒策略或未兑现的债）
依据      3/3 条声明有回执 · 2 个文件被核实（calc/add.py, tests/test_add.py）
```

## 这次记录暴露的一个真问题（已修）

同一个账本在这次修复之前读出来是这样的：

```
结论      已交付 · evidence=verified · phase=finalized
决定性事实 2 条
     59  step_verdict     步骤裁决 violated: no changed file fact
     60  debt_opened      e4: no changed file fact
依据      3/3 条声明有回执 · 2 个文件被核实（calc/add.py, tests/test_add.py）
```

一次**成功交付**的报告里写着「决定性事实 2 条」，而那两条是中途的插曲：模型先声称改了文件、
被裁决判为「没有改动事实」、记了一笔债，然后真的改了、债被结清、最后交付。

- 债 `e4` 已经 `debt_closed`，却还出现在事实列表里；
- 步骤裁决在**已交付**的运行里必然已被满足，列出来只会让人以为出了问题。

修法（`xenon/replay.py::why`）：只列「到结束为止仍然成立」的事实——未结清的债才出现；
已交付的运行不再列 `step_verdict`。已交付的运行证明它后来被修好了，那不是「决定性」事实。
两条用例锁住（已交付不列插曲 / 未交付仍列未结清的债）。

## 顺带记下的摩擦

| 现象 | 说明 |
| --- | --- |
| `heyroute.ai` 这组配置返回 `402 Payment Required` | 与 Xenon 无关（聚合商额度），换直连 `deepseek` provider 即正常 |
| 我一度以为 `xenon exec` 遇到 HTTP 错误退出码是 0 | **不是**：直接取 `$?` 得到 `3`（harness/provider 失败），早先看到 0 是 shell 管道把 `$?` 吃成了 `tail` 的 |
