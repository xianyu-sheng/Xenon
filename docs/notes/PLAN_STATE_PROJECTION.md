# 从 Pi 学三件事：落到 Xenon 的具体改法

对象：`02_Pi_00_仓库地图与分层.md` §12 的三条判断 + §12.5 四步待办。
本文只回答一个问题：**在 Xenon 现有代码上，哪一步真能做、改成什么样、怎么验收。**

---

## 0. 先纠三处（不改会带错进面试）

### 0.1 "缓存命中 97%" —— 本机实测 38% / 57%

```console
$ xenon stats --since all
模型  调用 2636 · tokens 16010401+853026 · 缓存命中 38%
$ xenon stats --since 7d
模型  调用 40 · tokens 156171+10931 · 缓存命中 57%
```

38% 是全部 328 份账本，57% 是近 7 天。**没有 97% 这个数**。面试说 38% 并解释
为什么低，比说 97% 被追问来源要好。

### 0.2 "改回 append-only 全量发送" 在 Xenon 上不能照抄

Pi 收全量历史是对的，因为**Pi 的一轮就是一次对话续写**。Xenon 的循环不是聊天：

`xenon/harness/llm.py:1594 build_messages()` 的注释记了一次实测——每个角色往
system 里追加自己的协议，结果 actor 请求 1280 token、plan/finish/reflect 只有
640，其中 640 是**整个 tool block**，每次换 phase 都按全价重算。

照抄"全量历史"会同时坏三件事：

1. **换 phase 就重算 tool block**：同一份 view 被 plan/act/finish/reflect 复用，
   它们的 system+tools 完全一样；插进历史就变成每个 phase 一份新前缀。
2. **回放不再是纯函数**：`ModelView.prefix_digest` 承诺"同一个 view → 同一份前缀"，
   带上历史就变成"同一份 view + 同一份历史"，而历史是磁盘状态，不是 view。
   `xenon replay` 的确定性会跟着塌。
3. **注意力稀释**：注释里那句"a transcript nobody re-reads"是实测结论，不是审美。

**结论**：症状（走很多步不交付）对，但解法不是"把历史塞回去"，是
**把"我做到哪了"投影到一个有界的 tail 块**。这也正好是 §12.2 给的 1、3 层。

### 0.3 Xenon 的"5 个 Gate"不是 gate，是 5 个 MCP 工具

`xenon_verify` / `xenon_audit` / `evidence` / `blocking_reason` / `run_task`。
它们核的是**世界变更**（声明 vs 收据 vs git）。下一节 C 步要加的
"视图变更校验"**不能再开第 6 个工具**——`scripts/check_direction.py` 的
`BUDGET` 锁死 5 个，这是硬约束。加在 `xenon_verify` 的 `scope` 里。

---

## A. 每一步都推"我做到哪了"（已实现：`xenon/kernel/view/progress.py`）

**问题**：`build_messages()` 每轮只发 `latest_respondable()` 一条事件 +
`_tail_context()`。进度只能靠模型主动 `get_state`。而
`xenon/kernel/contracts.py:1085` 的注释记了一次实测：

> 一次真实运行通过了测试、主动问了状态、读到 `debt: []`，
> 然后又花了 5 次调用重跑同一个测试，直到步数预算耗尽。

`obligations_status` 就是为这个加的——**但它是拉取式（pull），不是推送式（push）**。

**改法**（3 个文件，无新依赖）：

| 文件 | 改动 |
|---|---|
| `xenon/kernel/view/base.py` | 新纯函数 `progress_lines(view, *, limit=8) -> tuple[str, ...]`：从 `steps` / `step_verdicts` / `obligations_status` / `budget` 渲染 ≤8 行 |
| `xenon/harness/llm.py` | `_tail_context()` 末尾追加 `if lines := progress_lines(view): lines.append("Progress:\n" + ...)` |
| `xenon/harness/llm.py` | `build_messages()` 的 docstring 补一句：tail 每轮可变，**前缀不变** |

**三条硬约束**（写进 docstring，测试逐条守）：

1. **有界**：≤ 400 字符；超出按"还有 N 项"折叠，绝不截半行。
2. **确定性**：同 view → 同文本（可进 `prefix_digest` 的旁路校验，也可回放）。
3. **可缺省**：没有 steps 与 obligations 时整块不输出（短任务不受打扰）。

**验收**：

- `tests/harness/test_progress_projection.py`：同 view 两次渲染相等；预算耗尽输出
  `steps 12/12`；空 view 不输出；不含哈希/seq。
- ~~真实任务对比：同一 objective 跑 before/after，数重复次数 + 交付率。~~
  **已做，结论是否定的**：两臂 5/5 交付、步数与 token 无差异；本机 24 个「忙碌但
  未交付」的任务里 23 个是 `blocked`（权限/审批），不是状态失明。
  见 `docs/evidence/mcp-dogfood/2026-12-03-progress-ab.md`。
  所以 A 的价值改成两条，且都不是交付率：修掉 `get_state what="plan"` 的
  `AttributeError`；代价可测（≤400 字符，缓存命中 0.62→0.61 在噪声内）。

**成本**：一个 PR，半天。

**状态：已实现。** `progress_lines()` + `ModelView.closed_steps` + `_tail_context()` 尾部；
顺带修掉 `get_state what="plan"` 的 AttributeError（它读的 `step.status` 从不存在）。

---

## B. ~~失败原因回显~~ → 换成「已读且未变」的提示（先实验，别先写码）

**原假设已被三次零成本检查否掉**（全文见 `docs/notes/EXPERIMENT_REDUNDANT_READS.md`）：

1. 失败原因本来就在视图里（`error` 400 字符、`observation` 8000 字符）；
2. 37 个真实任务里 30 次重复调用，**29 次跟随成功**、只有 1 次跟随失败；
3. 其中 29 次是**跨 step** 的结构性重读——不是「忘了」，是绑定要求本 step 的收据。

所以 B 的目标改成：**「已读且自那以后没被改过」的提示能不能减少跨 step 重读。**
收益上限 30 次 / 37 任务 ≈ 0.8 次调用每任务；风险最低的实现是在 `_tail_context()`
末尾加最多 3 条去重路径，A/B 用环境变量开。

**停止规则先定好**：A0 臂的中位冗余重读 < 1 就放弃；A1 下降但证据退化也放弃。

**已实跑（5+5，交替）：A0 中位 2 / 均值 2.0 `[1,2,2,2,3]`，A1 完全相同。** 提示层无效——
重读是绑定要求，不是信息缺失。实验代码（环境变量开关、`ModelView.inspected`、
`_inspected_paths`、两条测试）已全部回滚。要动只能改绑定层复用收据，那是证据语义的
改动，收益上限 2 次调用/任务，**不值得**。详见 `EXPERIMENT_REDUNDANT_READS.md` §6。

---

## B（旧）. 失败原因回显，不回显成功 —— 已废弃，保留记录

**问题**：重复试探的根因是"不知道为什么失败"，不是"没见过成功"。

**改法**：`_tail_context()` 里追加**最近 3 条失败/被拒**，带已有原因码
（`BLOCK_CODES` / `why().code`），同一 target 去重：

```text
Recent failures (with cause):
- bash (permission_denied): rg -n ... in D:\Windows
- edit (unchanged): target already matches the patch
```

**不做**：最近 N 条原始结果。577 行的 `read` 输出进上下文，等于把 A 的收益吃回去。

**验收**：`tests/harness/test_failure_echo.py`——失败 3 条全出现；成功不出现；
同 target 只留最新；超长输出按行截断不截半行。

---

## C. 视图变更进账本（① 的落地，先写 1 页设计再动手）

现状：`xenon/ledger/events.py` 有 `CONTEXT_COMPACTED` / `CONTEXT_SUMMARY` /
`PLAN_UPDATED` / `STEP_VERDICT`，**但没有"忽略某条证据"这个事件**。
"superseded" 是 `build_model_view()` 的入参（`frozenset[int]`），算出来的，不记账。

**C1 账本**：新增 `EventKind.EVIDENCE_OMITTED = "evidence_omitted"`，payload：

```text
{target_seq, target_kind, reason, projection_version}
```

只存**引用**，不存被忽略事件的内容——否则同一份事实在账本里有两份，回放会漂。

**C2 投影**：`superseded` 的来源从"调用方传"改成"从账本 fold 出来"，
仍是纯函数：读事件流 → 得到 `frozenset` → 传给 `build_model_view()`。
这就是 Pi `buildSessionProjection` 的等价物。

**C3 第二套校验**（关键，且不新增工具）：新函数

```python
def verify_view_consistency(events) -> list[Problem]:
    # target_seq 存在；omit→omit 链无环；同一 target 幂等；投影重算一致
```

挂到 `xenon_verify(scope="consistency")`。两套校验的**误杀率特性要分开写**：

| | 世界变更 | 视图变更 |
|---|---|---|
| 核什么 | 外部证据（文件哈希、退出码） | 账本内部一致性 |
| 误杀率 | 受环境噪声影响（已有假指控 #509） | **天然零误杀**（只看自己） |
| 强度 | 强：能证明"世界真变了" | 弱：只能证明"账本自洽" |

**C4 回放升级**：从"我做过什么"到"模型当时看到什么、为什么"。
`tests/replay/` 加一条：同一账本 + 同一 omit 集 → 投影字节相等。

**成本**：设计半天 + 实现 1–2 天。**先写设计再写码**（这是项目已有纪律）。

### C 的状态（2026-12-03 回填）

动手前先查了现状，**一半已经存在**，所以没有照抄计划：

| 计划项 | 实际 |
|---|---|
| C1 新事件 `EVIDENCE_OMITTED` | **不需要**：忽略已经是账本事件——`USER_INPUT` + `kind="correction"` + `target_seq`（`xenon/kernel/steering.py`），只追加不改，正合 §12.1 的约束 |
| C2 投影折叠 | **已存在**：`SteeringState.consume()` 折叠出 `superseded`，`build_model_view()` 据此标记，模型看到 `"superseded": true`，事件本身不动 |
| C3 第二套校验 | **新增**：`xenon/kernel/view_consistency.py` |
| C4 幂等/回放 | 新增测试：同一事件流 replay 两次，投影必须相同 |

`check(events)` 报三类问题，全部只看账本本身：

| code | 含义 |
|---|---|
| `unknown_target` | 纠正指向一个不存在的 seq —— 投影会静默丢掉它，后来的人分不清"被忽略"和"没发生" |
| `future_target` | 纠正指向自己或未来。视图变更按定义只针对已写下的事 |
| `unexpected_target` | 非 correction 却带 `target_seq`。解析器会拦，但账本是 append-only，不是 only-to-us |
| `not_idempotent` | 同一事件流 replay 两次投影不同 —— 只有有状态消费者才做得到，而它故意是有状态的 |

接在已有表面上（**不新增第 6 个 MCP 工具**，`check_direction.py` 的 BUDGET 是硬约束）：

- `report["integrity"]["view"] = {valid, problems}` —— 与 `integrity.valid`（哈希链）**分开报**，
  否则读者会去找一个并不存在的坏文件；
- `xenon report` 的中文/英文渲染各多一行「视图一致性」；
- MCP `xenon_evidence` 返回整份 report，字段随之出现。

**误杀率**：在 263 份真实账本上跑一遍，0 问题。这与设计相符——它不看世界，只看账本，
所以天然零误杀，也天然证明不了"视图是对的"。

---

## D. 安全（③ 的落地，先只在文档里写清楚）

Xenon 现在已经是"fail-open 但必须留痕"：`trace_gap` 是 `EventKind` 的一等成员，
`#496` 的不变量写在 `docs/reference/TRACE_TEE.md`。

工业场景要补的不是代码，是**默认值声明**：

- 默认 fail-open（不阻断用户工具），但**每一步都留可证痕迹**；
- 换引擎走注入点（`TraceRecorder` 面向适配器，不面向模型）；
- 威胁模型分两层写进文档：防模型误操作（沙箱）／防人（权限 + 不可篡改审计 + 证据链）。

→ 落点是 `docs/reference/TRACE_TEE.md` 加一节「默认值与威胁模型」，不动代码。

---

## 不做什么

- **不把账本全量给模型**：哈希、被拒调用、20 条重复读，模型会解读哈希、会反复引用"上次被拒"。
- **不新增第 6 个 MCP 工具**（`check_direction.py` 的 BUDGET 是硬约束）。
- **不动 `build_messages()` 的"两件事"结构**：固定前缀 + 本轮事件，是可回放性的前提。

## 顺序

| 步 | 内容 | 工作量 | 立刻可验收 |
|---|---|---|---|
| A | 进度投影推送到 tail | 0.5 天 | 交付率、重复验证次数 |
| B | 失败原因回显 | 0.5 天 | 重复试探次数 |
| C | 视图事件 + 投影 + 第二套校验 | 2 天 | 投影可重算、consistency 全绿 |
| D | 文档：默认值与威胁模型 | 1 小时 | — |

## 面试口径（一句话）

> 我做的是 state-on-demand：固定前缀 + 本轮事件 + `get_state`。代价是模型必须知道该问；
> 我实测到"它问了、读到 `debt: []`、还是重复验证了 5 次"，所以先加 `obligations_status`，
> 再把一个 ≤400 字符的进度投影推到 tail——**前缀不动，缓存不掉**。
