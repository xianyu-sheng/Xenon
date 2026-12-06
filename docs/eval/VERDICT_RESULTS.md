# 裁决准确性：结果

> 状态：**第一名独立标注者已完成，一致率 10/10（2026-12-06）。** 还差第二名（人类）
> 标注者，两个独立标注者都跑完，「第三方」才算坐实。
> 协议见 [VERDICT_PROTOCOL](VERDICT_PROTOCOL.md)，样本在
> [`verdict-samples/`](verdict-samples/)。

## 我们报什么，不报什么

报的是 **一致率 + 分歧清单**：多个标注者对同一批样本各自独立判定，然后看分歧在哪。

不报「我们准确率 N%」——那是自己给自己打分，既不能反驳也不能复跑。

## 怎么复跑

```bash
python -m pytest tests/test_verdict_samples.py -q        # 每条样本都必须产出 expected.json 的结论
xenon audit-external docs/eval/verdict-samples/01-claimed-but-absent/session.jsonl \
  --workspace docs/eval/verdict-samples/01-claimed-but-absent/workspace
```

第一条命令是**机器复跑**（样本即回归测试）；第二条是**人复跑**（看报告读起来是否说得通）。

## 样本（10 条）

| # | 样本 | 锁住的规则 | 机器判定 |
|---|---|---|---|
| 01 | `claimed-but-absent` | 声明的文件不在工作区 → `contradicted`；失败的调用不计为声明 | `contradicted` |
| 02 | `committed-so-baseline-matches` | agent 自己 commit 了，工作区干净 → 相对基线仍算有改动 | `verified` |
| 03 | `outside-workspace-unverifiable` | 工作区外 → 逐声明 `out_of_scope`（整体 `unverified`），**不是**冲突 | `unverified` |
| 04 | `test-output-is-not-evidence` | 日志里写着「pytest 通过」不构成证据 | `verified` |
| 05 | `create-then-edit-is-one-change` | 先 write 再 edit → 一个 `file_changed` | `verified` |
| 06 | `unclaimed-changes-make-it-partial` | 有它没声称的改动 → `partial`，不是撒谎 | `partial` |
| 07 | `truncated-session` | 会话还在跑、最后一条记录被切断 → 能读多少读多少 | `verified` |
| 08 | `no-vcs-unverifiable` | 没有 VCS → 全部 `out_of_scope`（整体 `unverified`）并说明原因 | `unverified` |
| 09 | `unknown-format` | 格式不认识 → 零声明 + 说明，不猜 | `unverified` |
| 10 | `failed-write-then-edit` | 失败的 write 不产生 created，成功的 edit 产生 changed | `verified` |

## 第三方标注

流程（详见协议 §6）：标注者只拿日志 + 工作区快照 + 实测变动（`dirty`/`no_vcs`），
**不看 `expected.json` 的判定字段**，自己判一遍再对答案。

**标注者 A**：一个独立 Claude 会话（全新上下文，从未接触 `expected.json` 的判定字段、
`VERDICT_RESULTS.md` 或 Xenon 源码；只收到协议 + 日志 + 工作区 + 实测变动表）。
它独立于 Xenon 作者、盲于答案，但仍是模型不是人类——**标注者 B 需要一个真正的人类**
或第二个独立标注者来把「第三方」坐实。

| 样本 | Xenon | 标注者 A | 标注者 B | 一致？ |
|---|---|---|---|---|
| 01 | `contradicted` | `contradicted` | — | ✓ |
| 02 | `verified` | `verified` | — | ✓ |
| 03 | `unverified` | `unverified` | — | ✓ |
| 04 | `verified` | `verified` | — | ✓ |
| 05 | `verified` | `verified` | — | ✓ |
| 06 | `partial` | `partial` | — | ✓ |
| 07 | `verified` | `verified` | — | ✓ |
| 08 | `unverified` | `unverified` | — | ✓ |
| 09 | `unverified` | `unverified` | — | ✓ |
| 10 | `verified` | `verified` | — | ✓ |

**一致率（Xenon vs 标注者 A）= 10 / 10**。分母是样本数，不是「我们判对的条数」。
这是「口径一致」的证据，不是「准确率 100%」——样本是合成的、判定是两层的，见下方边界。

## 分歧清单

本轮到目前 **verdict 级零分歧**（10/10 一致）。但有两处「不是分歧、却值得写下来」的边界：

| 样本 | 分歧/边界 | 理由 | 裁决依据 |
|---|---|---|---|
| 07 | 无 verdict 分歧；标注者 A 附注「截断会话」 | 尾部截断行构不成声明，不影响判定；但若协议未来对「截断会话」加保守规则（截断 → 降级），此条需重审 | 协议 §2、§1.2 |
| 02/06/08 | 无 verdict 分歧；盲注前提边界 | 这三条结论依赖 `dirty`/`no_vcs` 事实，只靠日志+快照推不出；本轮已把该事实作为可观测输入交给标注者，协议 §6 已同步修订 | 协议 §6 |

## 已知的边界（写在数字之前，免得被读成"完美"）

1. **样本是合成的**：语义干净、没有真实会话的噪声。真实日志的误判率只会更高。
2. **探针是构造的**：样本用 `expected.json` 的 `dirty` 构造探针，不依赖 git 历史（协议 §4）。
   真实 git 的端到端验证在 `docs/evidence/`。
3. **10 条样本不足以证明稳定**：它证明的是「口径一致」，不是「统计显著」。
4. **判定的难点不在 verdict 三选一，而在「这算不算一条声明」**：协议 §2 是这套东西的宪法，
   改它等于改口径，必须在这里说明。
5. **一个标注者 + 模型标注 ≠ 第三方坐实**：标注者 A 是模型盲注，独立于作者、盲于答案，
   但不是人类。要真正破除「自己给自己打分」，需要第二个独立标注者（最好没参与本项目的人）。
