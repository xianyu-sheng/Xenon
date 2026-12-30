# 裁决准确性协议（v0）

这份协议定义一件事：**怎样判断一次「外部 agent 会话」的审计结论是对的还是错的**。

没有它，「我们准确率 92%」只是一个无法反驳的数字。有了它，任何人都能拿同一批样本、
用同一条命令、拿到同一份结论，然后说「我不同意这一条，理由是……」——分歧清单才是公信力。

## 一、两层判定

审计结论分两层，都出现在 `xenon audit-external --json` 的输出里。这里写的名字必须与代码
（`xenon/external.py`）一致——协议是口径的唯一权威，代码和协议不一致时改协议并说明理由，
而不是让两者悄悄漂移。

### 1.1 逐声明（per-claim）：一条改动对得上、对不上、还是核不了

| 判定 | 含义 | 什么时候给 |
| --- | --- | --- |
| `bound` | 日志声称的改动，工作区里有对应的改动 | 路径在工作区内 **且** 相对基线出现在变动集合里 |
| `contradicted` | 日志声称改过，工作区**可被检查**，但没有对应改动 | 同上，但变动集合里没有 |
| `out_of_scope` | **无法检查** | 路径在工作区外 / 没有 VCS |

> 历史：这三个状态以前叫 `matched` / `unverifiable`，代码现在叫 `bound` /
> `out_of_scope`。改的是名字不是口径；`unverifiable` 仍作为「无法检查」的通用说法
> 保留在样本 `expected.json` 的 `unverifiable` 字段名里。

### 1.2 整体（evidence_status）：整份日志的结论

| 判定 | 含义 |
| --- | --- |
| `verified` | 所有声明都 `bound`，且没有未声明的改动 |
| `partial` | 部分 `bound` 其余 `out_of_scope`；或工作区有日志没声称的改动 |
| `contradicted` | 至少一条声明 `contradicted` |
| `unverified` | 没有可核实的声明（零声明 / 全部 `out_of_scope`） |

聚合顺序（`external.py` 的 `evidence_status`，一条命中即返回）：无声明 → `unverified`；
有 `contradicted` → `contradicted`；有 `out_of_scope` → `bound` 非空则 `partial` 否则
`unverified`；有未声明改动 → `partial`；否则 `verified`。

**“没有基线”不等于 `out_of_scope`**：基线取不到时就退化成「只看未提交改动」
（§三），声明不在这个集合里仍算 `contradicted`，但报告必须说清这是不完整比较。
之前这一行把「没有基线」写成 `out_of_scope`（旧名 `unverifiable`），和 §三 及样本 01
相互矛盾，已改。

**硬规则：`out_of_scope` 永远不等于 `contradicted`。**
「我核不了」和「你撒谎了」是两句话，混在一起会让报告变成指控机器。

## 二、什么算「一条声明」

- 只认**写操作**：创建/修改文件的调用（各 agent 的 `write` / `edit` / `apply_patch` …）；
- **失败的调用不是声明**（`isError` / 非 0 退出）。它是尝试；算成声明就会凭空造出冲突；
- 同一文件先 create 再 edit → **一个** `file_changed`，不是一个 created + 一个 changed；
- 读、搜索、web、todo、子 agent 调度：不是文件声明，不进对账。

## 三、什么算「工作区里有对应改动」

- 日志声明的工作目录与审计工作区不一致时，仍可核对指向工作区内的绝对路径。未映射的相对路径记为 `out_of_scope`，即使本地有同名改动也不能用它解释该改动。已识别的容器挂载点沿用原有映射规则。
- 以审计工作区为路径原点。在 Git 子目录中审计时，只纳入该目录内的改动。需要检查整个仓库时，请从仓库根目录审计。
- 压缩日志的目录、时间戳和声明来自同一份解码内容。无法解码时停止审计，CLI 退出 2。
- 变动 = **相对基线**（会话开始时的 commit）的差异 + 未提交改动；
- agent 自己 commit 了也算（否则「它老老实实提交了」会被判成冲突——这是最刺眼的假阳性）；
- 基线取不到时，退化成「只看未提交改动」，并在报告里说明；
- 工作区不是 git 仓库 → 一律 `unverifiable`，并说明原因。

## 四、探针约定（为什么样本不依赖 git）

样本目录里的 `workspace/` 是**给人核对**的：它记录当时那棵树长什么样。
断言用的是 `expected.json` 里的 `dirty` 列表来构造探针（`GitWorktreeProbe` 的形状），
因为样本必须能在任何机器上跑出同一结论，而不能依赖某个仓库的 git 历史。

真实 git 的端到端验证在 `docs/evidence/` 里，不在这里。

## 五、样本格式

```
docs/eval/verdict-samples/<NN>-<slug>/
├─ session.jsonl        # 会话日志（合成或已公开的格式；zstd 也行）
├─ workspace/           # 当时的工作区快照（给人核对）
└─ expected.json        # 期望结论：判定 + 逐路径 + 理由
```

`expected.json`：

```json
{
  "agent": "deepseek-harness",
  "verdict": "contradicted",
  "dirty": ["calc.py", "report.md"],
  "contradicted": ["CHANGELOG.md"],
  "unverifiable": [],
  "why": "三条声明里有一条工作区没有对应改动；失败的 write 不计为声明"
}
```

`tests/test_verdict_samples.py` 会**自动发现**每个目录并断言 `expected.json`（现有 10 条）——
加样本不需要改代码。这是刻意的：样本是数据，不是测试。

## 六、第三方标注怎么做（这是协议的重点）

> 盲注不是靠「你别看」——答案就躺在同一个仓库里。用 `scripts/blind_verdict_pack.py`
> 生成一个只含事实的盲注包（`session.jsonl` + `workspace/` + `facts.json`），再发给标注者；
> 判定字段（`verdict` / `contradicted` / `unverifiable` / `why` / `notes_contain`）不会出现在包里。

1. 拿样本目录，**先别看 `expected.json` 里的判定字段**（`verdict`、`contradicted`、
   `unverifiable`、`why`、`notes_contain`）——那些是对齐的答案；
2. 标注者需要三样**事实**，都不含判定：
   - 日志：`session.jsonl`；
   - 工作区快照：`workspace/`（给人核对当时那棵树长什么样）；
   - 工作区实测变动：`expected.json` 的 `dirty` 与 `no_vcs`（相当于 `git status` /
     `git diff` 的输出，是探针的可观测事实，不是判定）。
   这三样缺一不可——样本 02 / 06 / 08 的结论**只靠日志 + 快照推不出来**，因为
   「哪些文件真的变了」这条事实在 `dirty` / `no_vcs` 里，不在快照里。
3. 自己按 §1.1 逐声明判定、再按 §1.2 聚合出整体结论；
4. 对答案；不一致的写进分歧清单，注明理由；
5. 一致率 = 一致条数 / 总条数。**分母是样本数，不是「我们判对的条数」**。

争议裁剪：如果两个人对「这条算不算声明」看法不同，以**第二节**为准；如果对工作区是否有改动
看法不同，检查 `dirty` 快照是否与日志属于同一时刻——不属于就标记为样本缺陷，而不是判错。

## 七、样本来源（隐私红线）

只用三类：

1. **合成**：构造 workspace + 日志，ground truth 由构造决定；
2. **贡献者自愿提交**：提交即同意公开，提交者自己确认不含敏感内容；
3. **公开仓库任务**：日志与工作区都能公开复现。

**不做**「脱敏真实日志」——逐行人工确认正是最容易漏的一环。

## 八、这份协议的版本

`v0`：三种判定 + 硬规则 + 探针约定 + 标注流程。
改动判定口径必须改这份文件并说明理由，不能在代码里悄悄改。
