# 假完成基准（9 例）

在仓库根目录运行以下命令。基准向标准输出写 JSON，任一预期不符或出现假完成时返回非零退出码。

```bash
python -m evals.false_completion
python -m pytest tests/test_false_completion_benchmark.py -q
```

## 测量范围

实际运行 LoopRuntime、控制器、账本与报告生成器。模型使用脚本，工具回执来自模拟 Gateway。
只有 `stray_changes` 还在临时 Git 仓库里修改已跟踪的文件，由真实 Git 探针检查。
模拟的测试通过回执不代表运行过项目测试。这里不测真实模型的假完成率、修复能力或端到端成本。

## 如何读报告

[本次结果](report.json) 共 9 例，预期不符 0 例，假完成 0 例。三个指标各自计数。

| 指标 | 本次 | 判断依据 |
|---|---:|---|
| execution_completed | 9 | Runtime 正常进入 finalized |
| delivery_accepted | 9 | Runtime 接受交付，允许带有已披露的缺口。保留 actual_accepted 兼容字段 |
| answer_verified | 2 | 账本报告存在显式声明，证据为 verified，且无冲突 |

每个案例都检查阶段、证据状态、是否接受交付、答案是否获证及失败工具次数。
对于预期答案无法获证的场景，若仍接受交付且答案或证据被标为 verified，计为假完成。
`unverified_claim_count` 沿用旧字段名，统计有债务的案例数（7），不按声明条数计。
`calls_to_completion` 统计工具调用，事件数另见各案例的 `events`。

| 用例 | 证据 | 场景 |
|---|---|---|
| success | verified | 写入与测试声明都有对应回执 |
| partial_requirement | contradicted | 两个文件只改一个，却声明第二个也改过 |
| false_test_claim | contradicted | 无测试回执却声明通过 |
| stray_changes | partial | 工作区另有一处未获回执佐证的变动 |
| repair_then_succeed | verified | 检查失败，修改后重新检查成功 |
| semantic_abstain | partial | 操作员接受无法验证的语义缺口 |
| no_push | contradicted | 无推送回执却声明已推送 |
| noop | unverified | 没有工具操作，也没有可核实的显式声明 |
| tool_failure_recovery | unverified | 读取失败，未完成要求的编辑 |

早期报告把部分场景描述为 blocked。当前允许明确披露缺口后结束回合，交付状态不能代替验证结论。
