# 对照实验：进度投影到底有没有用

日期：2026-12-03。对象：`#510` 推到 tail 的 `Progress:` 块。
结论先说：**在这个任务类上测不出差异；而历史账本说明「走很多步不交付」这个失败
模式在本机主要是权限阻塞，不是状态失明。**

## 1. 假设

> 模型看不到「我做到哪了」，于是重复验证、迟迟不交付。把进度推到每轮 tail
> 能减少重复验证、提高交付率。

## 2. 设计

| 项 | 取值 |
|---|---|
| 夹具 | `.git/exp/repo`（3 文件：`calc.py` / `test_calc.py` / `README.md`，初始 `3bdc4cc`） |
| 任务 | 加 `mul()`、加测试、跑 pytest 证明、报告 |
| 两臂 | `old` = `65f0820`（无进度块，worktree + `PYTHONPATH`）；`new` = `99d4721` |
| 控制 | 同一模型（`deepseek/deepseek-flash`）、同一 `--max-steps 8`、`--permission bypass`、每次跑前 `git reset --hard 3bdc4cc && git clean -fd` |
| 顺序 | 交替（old, new, old, new…），避免延迟漂移冒充效应 |
| 重复 | 每臂 5 次 |

一次开跑前先确认了旧代码真的能跑：`PYTHONPATH=.git/exp/old python -c "import xenon"` →
`D:\Xenon\.git\exp\old\xenon\__init__.py`。

## 3. 结果

```text
metric                   old         new
delivered                5/5         5/5
evidence            verified    verified
seq                    115.6       115.8
tool_calls               5.6         5.8
repeat_calls             1.4         1.2
test_calls               1.2         1.0
verdicts                16.0        16.0
control                  2.0         1.6
llm_calls                8.0         7.8
prompt_tokens        28462.8     25700.4
cache_hit               0.62        0.61
```

逐次看（噪声范围）：

```text
old: delivered 5/5 · repeat calls [0,0,1,2,4] · test calls [1,1,1,1,2] · seq [87,90,108,133,160]
new: delivered 5/5 · repeat calls [0,0,2,2,2] · test calls [1,1,1,1,1] · seq [90,90,133,133,133]
```

**判定：无差异。** 两臂都 5/5 交付、`verified`、工具调用与 token 差在 ±2 / ±2.8k 内，
重复调用与测试重跑没有方向性差别。缓存命中 0.62 vs 0.61，说明 tail 块没有伤到前缀。

## 4. 为什么测不出：去看历史账本

260 份本机账本（`~/.xenon/ledger/task-*.jsonl`）：

```text
交付 160 · 未交付 100
≥6 次工具调用的「忙碌任务」101 个：交付 77 · 未交付 24
未交付的 24 个里，最后状态是 blocked 的：23 个
policy_decision 的 cause：permission_denied ×1、needs_approver ×1（其余没有 cause 字段）
```

也就是说：**本机的未交付主要是「被权限/审批挡住」和「零工具调用的空转轮」**，
不是「走很多步、忘了自己在哪」。这次实验的任务在两种配置下都不缺状态，所以
进度块没有可改善的空间——**不是它无效，是这个失败模式在这里不存在**。

顺带一个实证：冒烟跑用 `--permission auto-edit` 时，`verify`（跑 pytest）
直接 `permission_denied → needs_approver → blocked`，非交互环境下没有批准入口：

```text
policy_decision: capability=verify cause=permission_denied reason="verify requires a grant"
policy_decision: kind=veto cause=needs_approver reason="escalation needs an approver:
                 no interactive terminal; re-run with --permission bypass or from a TTY"
```

## 5. 结论（三条，按重要性）

1. **不能拿「提高交付率」当这个改动（#510）的理由。** 在本机能观测到的数据上，
   它没有改变交付率、步数或重复验证次数。写进面试之前必须改口径。
2. **交付率真正的杠杆是审批路径**：24 个忙碌未交付里 23 个 `blocked`。
   值得单独开一条 issue——非交互环境下的 `verify` 授权（`auto-edit` 不含 `verify`）
   让任务在「已经改对、只差跑一次测试」时停住。
3. **#510 仍值得保留**，但理由是另外两条，与交付率无关：
   - 它修掉了一个**真崩溃**：`get_state what="plan"` 读 `step.status`，
     `StepContract` 从来没有这个字段，`getattr` 默认值又是饿求值 → 任何有步骤的
     计划都会抛 `AttributeError`；
   - 代价可测：块 ≤400 字符（样本 90 字符），缓存命中 0.62 → 0.61 在噪声内。

## 6. 要推翻这个结论需要什么

- 一个**真的会丢状态**的任务类：步数 20+、跨多轮、验收条件不显然
  （例如「跑全量测试 + 不许有游离改动」）。本机账本里这类样本是 0，所以先得造。
- 或者换一个更容易迷失的模型（当前 `deepseek-flash` 在 3 文件任务上 5/5 全中）。

## 复现

```console
$ PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe .git/exp/run_experiment.py 5
$ PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe .git/exp/metrics.py
```

实验脚本与 10 份账本在 `.git/exp/`（不进主仓）。
