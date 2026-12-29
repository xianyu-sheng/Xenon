# 五份社区 PR 的声明与行为复核

在查看本次 diff 前，按关联 Issue 预先列出下列检查点。这是维护者对已合并
PR 的回顾性抽查，不是盲测。每例只评价列出的条件，不代表整个 Issue 已满足。

| 样本 | 事前选定的验收条件 |
|---|---|
| [#548](https://github.com/xianyu-sheng/Xenon/pull/548) / #120 | 独立 typecheck 作业，至少三个模块通过，检测未使用的 ignore，文档说明扩展方式。 |
| [#563](https://github.com/xianyu-sheng/Xenon/pull/563) / #559 | 区分相同通过总数下的不同节点、先失败再重试和无明细旧回执。 |
| [#564](https://github.com/xianyu-sheng/Xenon/pull/564) / #560 | 冻结断言能先失败后通过，材料变化或非业务失败不得被计为修复。单独核对过程中修改后恢复的覆盖范围。 |
| [#569](https://github.com/xianyu-sheng/Xenon/pull/569) / #566 | 连跑两次，正常时运费 0 → 8、节点失败后通过、链有效。修改首条后报告拒绝、CLI 退出 2、MCP 链无效。 |
| [#570](https://github.com/xianyu-sheng/Xenon/pull/570) / #545 | 三种回滚失败均阻断，成功回滚保留警告。CLI 与 MCP 在有无快照时一致，读取不改账本。 |

## 路径核对

[冻结样本](declarations.json)保存 GitHub PR 的目标提交、head、共同祖先和
正文声明块中的路径。先用完整正文复查，再仅凭保存的声明块回放。五份最终
声明按表中顺序各有 3、9、5、2、1 个路径，均与共同祖先到 head 的 Git
差异相符。六份输入（含下述旧版）全部为 file_path，answer_verified 均为
false。没有观察到比同信息 Git 对照多识别的错误。

- #564 固定在 396bbf1。2026-12-26 09:18:18 UTC 的正文漏报
  `xenon/ledger/store.py`，本次复跑得到 partial。12 月 27 日
  04:12:33 UTC 补报后得到 verified，仅限路径。GitHub 上的
  [失败](https://github.com/xianyu-sheng/Xenon/actions/runs/52055118987)
  和[成功](https://github.com/xianyu-sheng/Xenon/actions/runs/52055200007)
  分别发生在编辑前后。历史构件下载返回 403，无法据此确认当时失败的具体原因。
- #563、#569、#570 在可读取的创建版本中已有相同路径。#548 未取得编辑历史，
  只能核实当前正文。样本已经合并，不能用于估计未完成 PR 的误放行率。
- #570 直接比较目标提交与 head 会列出六个路径。共同祖先 a8edb53 到
  head 仅有一个，排除了目标分支独有的五处变化。

在装有当前 Xenon 的可信完整检出中运行。脚本仅检出数据，调用可信 Review
和只读 MCP，不执行历史测试。需保留原 PR 的 Git 对象。

```bash
for n in 548 563 564 569 570; do
  git fetch origin "refs/pull/$n/head:refs/xenon-audit/$n"
done
python docs/evidence/pr-audit/declared.py
```

## 行为抽查

以下为独立步骤。在已审阅的各历史 head 的隔离工作目录，使用 Linux、
Python 3.12 和该版本源码，禁用 pytest 第三方插件自动加载。五例满足上表
选定条件，不能从路径结论直接推导。

| PR | 命令与观察 |
|---|---|
| #548 | 复查 workflow、配置和贡献指南。独立 typecheck 作业运行的 `python -m mypy` 通过三个模块。另传入含 `x: int = 1  # type: ignore` 的临时文件，检出 unused-ignore。 |
| #563 | `python -m pytest tests/ledger/test_case_history.py` 通过 6 项。同为 100 项通过时，节点仍能区分 passed、not_recorded、unknown。重试把断言从 `== 200` 放宽为 `<= 200`，只能证明节点先失败后通过。 |
| #564 | `python -m pytest tests/ledger/test_regression.py` 通过 24 项。受控写入被拒、写后恢复两种场景即使运费从 0 变 8 也需要人工复核。后者有两次写入记录，未证明能连续监测外部写入。 |
| #569 | `PYTHONPATH=. python docs/evidence/regression-replay/run.py` 连跑两次均符合预期。正常报告 fixed_for_scenario，篡改后报告 LedgerError，CLI 和 MCP 均识别失效。 |
| #570 | `python -m pytest tests/kernel/test_plan_runtime.py -k rollback_gate_with_and_without_snapshot` 通过 4 项，包括冲突快照和无快照两种读取方式。 |

历史 CI 与本地抽查分开看。#563 的[三版 Python 作业](https://github.com/xianyu-sheng/Xenon/actions/runs/51914838775)
失败步骤为补丁覆盖率门禁。其余四例的历史测试作业通过。五例均跳过了
离线作业，不能据此声称历史全套检查通过。
