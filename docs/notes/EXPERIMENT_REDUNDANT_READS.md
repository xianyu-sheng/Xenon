# 实验设计：冗余重读（原「失败原因回显」的替代）

日期：2026-12-03。对象：`PLAN_STATE_PROJECTION.md` 的 B 层。
结论先说：**原 B 的前提被三次零成本检查否掉了；真正存在的是另一件事——跨 step 的重复读取。**

---

## 1. 原假设与它的预测

> 模型重复试探，是因为**看不到失败原因**；把最近 N 条失败连同原因码回显，能减少重复。

如果成立，应当观察到：

- 失败调用之后，同一个（工具 + 参数）在**若干轮内再次出现**；
- 下一轮的视图里**没有**这次失败的原因。

## 2. 三次零成本检查（都没跑模型）

### 检查 1：原因本来就在视图里

`xenon/kernel/view/base.py:_summary()` 对 `tool_receipt` 的输出：

```python
if receipt.get("error"):
    item["error"] = _clip(receipt["error"], 400)
observation = str(receipt.get("observation") or "")
if observation:
    item["observation"] = _clip(observation, _RECEIPT_CONTENT_CHARS)   # 8000
```

失败原因和工具输出都在 `working_set` 里，`latest_respondable()` 每轮都会发最近一条。
**「当场看不见原因」不成立。**

### 检查 2：重复调用几乎不发生在失败之后

真实工作区 37 个任务（`Temp/xenon-e2e-*` 的夹具已排除）：

```text
重复调用（同工具 + 同参数）总数 30
  上一次成功：29
  上一次失败： 1        ← 就是你我的实验任务
```

**重复的动机不是「上次失败」，是「上次成功」。** 原假设的对象不存在。

### 检查 3：这些重复是跨 step 的结构性重读

同一份语料，只统计「中间没有修改过该路径」的重复（排除编辑后重读这种正当行为）：

```text
冗余重复 30 次：read 28 · test 2
落在 16 个任务里（37 个中的 43%）
同一 step 内 1 次 · 跨 step 29 次
```

**29/30 是换了 step 之后重新读同一个文件。** 这不是「忘了」，是步骤绑定需要
本 step 的收据。修法不在提示词层，而在「绑定能不能复用上一步的收据」。

---

## 3. 两个候选修法（代价不同）

| | A. 提示层：告诉模型「已经读过，且没变」 | B. 绑定层：允许跨 step 复用收据 |
|---|---|---|
| 改动 | `_tail_context()` 加一行，≤3 条，去重 | 改 `since_seq` 语义 / 证据绑定 |
| 风险 | 低：只影响提示，不改判定 | **高**：收据跨 step 复用会动摇「这个 step 真的看过吗」 |
| 收益 | 未测 | 未测 |
| 可回退 | 删一个函数调用 | 要回滚证据语义 |

**先做 A 的 A/B，B 不动。** 理由：B 动的是证据语义，而收益上限只有 0.8 次调用/任务
（30 次 / 37 个任务）。

---

## 4. A/B 设计（A 方案）

### 夹具

`.git/exp/redundant/`：一个 4 文件的小仓，任务要求**跨 4 个 step 修改同一个文件的不同函数**：

```text
calc.py        add / sub / mul / div —— 每个 step 改一个函数
test_calc.py   test_add / test_sub / test_mul / test_div
README.md      每个函数一行说明（也要被改）
run.py         调用四个函数并打印
```

任务文本固定：

> 依次修好 calc.py 里 add/sub/mul/div 的四个 bug（每个函数一个），
> 每修一个就更新对应测试与 README 里的说明，最后跑 pytest 证明全绿。

这样每个 step 的绑定都指向 `calc.py`，**结构上必然出现「同一文件被反复读」**。

### 两臂

| 臂 | 内容 |
|---|---|
| `A0` | 现状 |
| `A1` | `_tail_context()` 末尾加：`Already inspected (unchanged since): calc.py, README.md`，最多 3 条，去重，只列**读过后没有写入**的路径 |

A1 通过环境变量 `XENON_HINT_INSPECTED=1` 开关，**只为实验存在**；实验结束就删。

### 度量（全部来自账本，确定性）

1. `redundant_reads`：同路径、中间无写入的重复 `read` 次数（主指标）；
2. `tool_calls` / `step_started`；
3. `delivered` + `evidence_status`（**回归**：不能为了省调用把证据弄坏）；
4. `unverified_paths`（回归：不能漏改）。

### 协议

- 模型固定 `deepseek/deepseek-flash`，`--max-steps 12`，`--permission auto-edit`；
- 每臂 5 次，**交替**跑（A0, A1, A0, A1…），每次跑前 `git reset --hard <fixture> && git clean -fd`；
- 记录每次的账本路径，指标脚本从账本算，不用模型自述。

### 停止规则（先定好，防止事后找理由）

- 若 **A0 的 `redundant_reads` 中位数 < 1**：形状没复现 → **不做这个改动**；
- 若 A1 的 `redundant_reads` 没有下降，或 `evidence_status` 变差：**不做**；
- 若 A1 下降且证据不退化：再决定要不要进主线（并删掉环境变量开关）。

---

## 5. 这次设计用到的判据（可复用）

1. **先证明现象存在**：37 个真实任务、30 次重复、29 次跟随成功——比任何设计直觉都硬；
2. **再证明现象不是别的机制**：29/30 跨 step，说明是结构性的，不是记忆性的；
3. **最后给出停止规则**：中位数 < 1 就放弃。没有停止规则的实验，结论一定会往「有效」漂。

## 复现

```console
$ PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe .git/exp/redundant_scan.py
```

（脚本留在 `.git/exp/`，不进主仓；它按 workspace 排除夹具、按 step 分组、按写入切分重复。）
