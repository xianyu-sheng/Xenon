# 裁决准确性：结果（骨架）

> 状态：**样本已就位，第三方标注尚未开始。** 这份文件在标注完成后才会有数字。
> 协议见 [VERDICT_PROTOCOL](VERDICT_PROTOCOL.md)，样本在
> [`verdict-samples/`](verdict-samples/)。

## 我们报什么，不报什么

报的是 **一致率 + 分歧清单**：三个人对同一批样本各自独立判定，然后看分歧在哪。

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
| 03 | `outside-workspace-unverifiable` | 工作区外 → `unverifiable`，**不是**冲突 | `unverified` |
| 04 | `test-output-is-not-evidence` | 日志里写着「pytest 通过」不构成证据 | `verified` |
| 05 | `create-then-edit-is-one-change` | 先 write 再 edit → 一个 `file_changed` | `verified` |
| 06 | `unclaimed-changes-make-it-partial` | 有它没声称的改动 → `partial`，不是撒谎 | `partial` |
| 07 | `truncated-session` | 会话还在跑、最后一条记录被切断 → 能读多少读多少 | `verified` |
| 08 | `no-vcs-unverifiable` | 没有 VCS → 全部 `unverifiable` 并说明原因 | `unverified` |
| 09 | `unknown-format` | 格式不认识 → 零声明 + 说明，不猜 | `unverified` |
| 10 | `failed-write-then-edit` | 失败的 write 不产生 created，成功的 edit 产生 changed | `verified` |

## 第三方标注（待填）

流程（详见协议 §6）：**先别看 `expected.json`**，自己判一遍，再对答案。

| 样本 | Xenon | 标注者 A | 标注者 B | 一致？ |
|---|---|---|---|---|
| 01 | `contradicted` | — | — | — |
| 02 | `verified` | — | — | — |
| 03 | `unverified` | — | — | — |
| 04 | `verified` | — | — | — |
| 05 | `verified` | — | — | — |
| 06 | `partial` | — | — | — |
| 07 | `verified` | — | — | — |
| 08 | `unverified` | — | — | — |
| 09 | `unverified` | — | — | — |
| 10 | `verified` | — | — | — |

**一致率 = 一致条数 / 10**（分母是样本数，不是「我们判对的条数」）。

## 分歧清单（待填）

每一条分歧都要写：哪个样本、谁判了什么、理由是什么、最后按协议的哪一条裁。

| 样本 | 分歧 | 理由 | 裁决依据（协议章节） |
|---|---|---|---|
| — | — | — | — |

## 已知的边界（写在数字之前，免得被读成"完美"）

1. **样本是合成的**：语义干净、没有真实会话的噪声。真实日志的误判率只会更高。
2. **探针是构造的**：样本用 `expected.json` 的 `dirty` 构造探针，不依赖 git 历史（协议 §4）。
   真实 git 的端到端验证在 `docs/evidence/`。
3. **10 条样本不足以证明稳定**：它证明的是「口径一致」，不是「统计显著」。
4. **判定的难点不在 verdict 三选一，而在「这算不算一条声明」**：协议 §2 是这套东西的宪法，
   改它等于改口径，必须在这里说明。
