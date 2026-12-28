# 历史社区 PR 的分层复核

以原 Issue 和提交说明为验收依据。两例已在项目中公开，属于回顾性复核，不计入盲测。
沿用 [原始路径声明](results.json)，不从本轮 diff 生成预期。

| 样本 | 内容约束 | 独立验收条件 |
|---|---|---|
| [#532](https://github.com/xianyu-sheng/Xenon/pull/532) / [#529](https://github.com/xianyu-sheng/Xenon/issues/529) | 仅修改报告摘要和对应测试 | 无矛盾、无缺口、已交付且链有效时，partial、unverified、verified 三种状态都不得将未核验描述为没有声明。回答已核验时保持原摘要，签名、键、决定、原因不变。 |
| [#533](https://github.com/xianyu-sheng/Xenon/pull/533) / [#528](https://github.com/xianyu-sheng/Xenon/issues/528) | 只增加 MCP 测试，不改生产逻辑 | 同一日志和基线下，已提交变动、未变、越界的 CLI 严格退出码分别为 0、1、0。CLI 与 MCP 各自检查状态、路径分类、file_path 和未核验回答。两端同时返回错误值也应被测试识别。 |

## 结果与适用范围

两份历史 PR 的说明均无 `xenon-paths` 区块。使用 09ea561 构建的 wheel 和
同版本 Review 入口复跑，原文只得到变更清单。使用原维护者清单，两例均匹配。
两份历史 CI 的 head 已与 GitHub 记录逐一对照，各有 10 项成功（含 Codecov
patch）、1 项全量离线任务跳过。以下 Review 结果均为事后复跑。

| 输入 | [#532 历史 CI](https://github.com/xianyu-sheng/Xenon/actions/runs/49264954309) | [#533 历史 CI](https://github.com/xianyu-sheng/Xenon/actions/runs/49268601393) |
|---|---|---|
| 原说明 | 无声明，无法核对 | 无声明，无法核对 |
| 维护者声明 | 2 个路径匹配 | 1 个路径匹配 |
| 多报 absent-control.txt | 指出缺少该文件 | 指出缺少该文件 |
| 合成的未完成版本 | 仍匹配 | 仍匹配 |
| 原 head 的本地专项复测 | test_delivery_report.py 20 通过 | test_mcp_server.py 58 通过 |
| 未完成版本的本地专项复测 | 17 通过，3 失败 | 55 通过，指定新增测试时未收集到用例 |

**#532**。生产差异仅一处摘要字面量。独立调用 gate_verdict，对照基线和
原 head 的六组输入，函数签名、返回键、decision 和 reasons 一致。三组已核验
回答的摘要不变，三组未核验回答均修正。未穷举 CLI 退出码。合成对照保留新测试，
只在旧实现末尾追加一行注释，三组未核验摘要断言均失败。

**#533**。原 head 仅修改测试文件，三种场景都分别断言 CLI 与 MCP 结果。
在临时副本中把共享外部报告的 answer_verified 强制改为 true，三项均在 CLI
断言失败。再从原 head 另取副本，仅改 MCP 序列化前的同一字段，三项均在 MCP
断言失败。若只在基线测试文件加注释，文件级 pytest 仍成功。单独选取
`-k strict_cli_and_mcp_audit_path_evidence` 时退出 5。此对照说明仅凭现有测试
通过无法推出要求的回归场景已补齐。测试名称用于定位，覆盖范围由断言与反例复核。

两份原提交均满足上述复核范围。错误对照由维护者构造，未提交到贡献者分支，
未运行历史全套 CI。Review 的路径结果与直接比较声明和 Git 清单一致。
与普通测试相比，独立路径清单可以揭示多报路径，但手工做同样的集合比较也能发现。
这些样本未展示额外的行为判别能力。所有路径报告均为 file_path、answer_verified=false。
不根据这两例估算错误率或归因作者。

## 离线复跑路径对照

在可信源码根目录、装有当前 wheel 的独立 Python 环境中运行。首次准备历史
Git 对象需要联网。脚本从本地仓库按固定 SHA 获取对象，只在临时库生成对照，
不会运行历史 PR 中的 Python 程序。

```bash
git fetch origin refs/pull/532/head refs/pull/533/head
python docs/evidence/pr-audit/controls.py
```

每个样本应依次返回 null、true、false、true。脚本以空正文模拟无声明，
使用维护者清单构造有声明正文。完整历史 SHA 见 [results.json](results.json)。
行为实测与路径脚本分开。在已审查且隔离的对应 head 中，分别执行
`python -m pytest tests/test_delivery_report.py -q` 和
`python -m pytest tests/test_mcp_server.py -q`。本轮本地复测使用 Linux、Python 3.12。
