# 社区 PR 路径复核

维护者在可信检出中运行 [run.py](run.py)，让独立安装的 Xenon 通过只读 stdio MCP
检查另一个工作区。输出只回答一个问题：维护者从 PR 说明和任务范围整理的文件清单，
是否与实际变更和 `xenon_verify` 的路径证据一致？

[五份社区 PR 的原始路径声明与行为复核](declared.md)包含同一提交更新声明前后的对照。

## 每次评审

1. 记录 Issue 范围、PR 说明、目标分支 SHA 和 PR head SHA。先按说明独立列出预期路径，
   不从 diff 反推声明。说明不完整时标注推断来源，请贡献者确认。重命名列出旧新两端。
2. 在隔离环境准备干净的 PR 检出，使用两端的 merge-base，切勿用当前 main 代替原始基线。
   使用可信版本的脚本和 wheel。脚本不安装或运行 PR 中的程序，不解析 PR 正文为命令。
3. 核对输出、逐项审查内容，再在隔离环境跑测试。区分作者自报、CI 和维护者实测。
   记录未覆盖条件。合并前重新核对 head，发生变化就重审。
4. 只将此结果用作评审附件。Git 与 MCP 共享 Git 数据源，不构成两份独立的行为证据。
   没有会话日志时，无法证明编辑顺序、作者或工具调用历史。测试通过也不能证明所有需求成立。

参见[历史 PR 验收与同路径反例](acceptance.md)，对照原说明、维护者声明和遗漏实现的合成版本。

## 复跑两个历史 PR

在可信 Xenon 源码根目录，准备已安装 Xenon 的独立环境。以下命令假定
origin 指向 xianyu-sheng/Xenon。历史样本用 ccb3c21 的 wheel。若使用其他版本请记录版本。
在临时目录创建独立工作树，避免改动当前分支。

```bash
set -eu
git fetch origin refs/pull/532/head refs/pull/533/head
tmp=$(mktemp -d)
base=8b59304a6e790c42501019580a3627a45969e5ce
a=39fa65a7bb7c660c54218aea78828d03f1466a1f
b=b209b88da77bd1c906f7276951b8460040efa339
git worktree add --quiet --detach "$tmp/532" "$a"
git worktree add --quiet --detach "$tmp/533" "$b"
python -I docs/evidence/pr-audit/run.py "$tmp/532" "$base" "$a" xenon/report.py tests/test_delivery_report.py
python -I docs/evidence/pr-audit/run.py "$tmp/533" "$base" "$b" tests/test_mcp_server.py
git worktree remove "$tmp/532"
git worktree remove "$tmp/533"
rmdir "$tmp"
```

退出 0 仅表示路径一致，1 表示没有获得一致的路径结论。输入、环境或 MCP 错误也必须停止验收。
这里限定普通 UTF-8 文件路径、完整的提交 SHA 和非空声明。没有明确文件范围的 PR 转人工评审。
输出包含路径，公开前检查隐私。

## 2026-12-14 回溯验收

[原始路径结果](results.json) 按下表顺序保存。两份报告的 scope 均为 file_path，
answer_verified 均为 false。以下测试在运行脚本之外独立执行。

| PR 与声明来源 | 路径核对 | 维护者独立复测 |
| --- | --- | --- |
| [#532](https://github.com/xianyu-sheng/Xenon/pull/532) 的 gate_verdict 与测试说明，结合 [#529](https://github.com/xianyu-sheng/Xenon/issues/529) 定位实现文件 | 2 项匹配 | 原始 head 上 test_delivery_report.py 20 项通过。仅将新测试放在原基线上，3 项失败、17 项通过。 |
| [#533](https://github.com/xianyu-sheng/Xenon/pull/533) 明确限定 tests/test_mcp_server.py | 1 项匹配 | 原始 head 上 test_external_audit.py 和 test_mcp_server.py 共 125 项通过。进程内临时令 ExternalAudit.evidence_status 恒返回错误值，三个新用例全部失败。 |

反例：在第一条命令中漏列测试文件，得到 partial 和 undeclared。给第二条多报
xenon/report.py，得到 contradicted 和 missing。两者均退出 1。错误 head 与重复路径被拒绝。
这是已合并 PR 的回溯复核，无法据此推算真实假完成率或贡献者节省的时间。

## GitHub 上的 Xenon Review

在指向 main 的 PR 描述中填写一个可选区块，每行一个仓库相对路径。例如：

````markdown
```xenon-paths
xenon/report.py
tests/test_delivery_report.py
```
````

重命名要列出新旧路径。最多 100 行有效声明，每条最多 512 个字符，
使用正斜线。首尾空白会被去除，特殊文件名请人工核对。

打开、重开、更新提交、编辑说明或标记为待评审时，[工作流](../../../.github/workflows/xenon-review.yml)
会生成独立的 Path evidence 检查。打开 Actions → Xenon Review → Summary 查看结果，
完整路径清单见本次运行的 xenon-review JSON 附件，保留 14 天。无需 API Key。
CI 负责构建与测试，Codecov 展示覆盖率变化，Xenon 只检查作者列出的路径范围。

| 输入 | 检查表现 | 维护者处理 |
| --- | --- | --- |
| 清单与 Git 和 MCP 一致 | 成功 | 仍需审查内容、测试与需求 |
| 未提供清单或留空 | 警告并生成 Git 清单，任务可成功，paths_agree 为 null | 未核验，补充 PR 描述可重跑 |
| 多报、漏报、其他不一致 | 失败，展示差异 | 复核声明或提交 |
| 无效输入、过期 head 或执行异常 | 失败 | 不授予任何验证结论，检查日志 |

自动检查与上面的维护者独立声明分开。PR 作者可以修改描述，不能据此证明需求完成。
工作流使用 pull_request、只读内容权限和目标分支的 Xenon，候选工作树仅用作数据。
不使用 PR 提供的依赖、API 密钥或评论权限。审查工作流本身发生变化时需人工复核。
当前从公开 origin 读取 PR 引用。手动运行可选择 #532 或 #533，使用已记录的声明复核，
不把历史样本当作当时作者填写过的区块。fork 的运行仍受 GitHub 审批规则约束。

## 直接提交到 main

维护者直接提交时，每个提交都在正文中写上面同样的 `xenon-paths` 区块。
先按任务范围列清单，范围变化时说明原因并修订。不要从待核验的 diff 自动生成清单。
提交后、推送前，在仓库根目录用安装了当前 Xenon 的 Python 运行：

```sh
python docs/evidence/pr-audit/review.py --commit .
```

命令从 HEAD 的提交信息读取声明，和第一父提交比较，在标准输出返回 JSON。
只在 `paths_agree=true` 时以 0 退出。未声明、格式错误、工作树不干净
或路径不符时，先检查原因再推送。保存报告时请重定向到仓库外。

推送到 main 后，Actions 用此次 main 的 Xenon 复核本次推送第一父链上的
每个提交，每个 SHA 单独保存一份报告。合并提交只核对合并带入的净变化，
分支内的提交不会重复核对。缺声明的提交（包括 GitHub 默认的合并信息）
在 Actions 中只警告并列出路径，不能算通过核验。格式错误或路径不符会使检查失败。
初次建分支或旧端点不在第一父链上的改写不做推断，检查会失败。
这是推送后的检查，不能阻止已经发生的推送。审核器本身有变更时仍需人工检查。

路径核验不证明测试通过。参见[性能与冗余审计](../performance-audit/README.md)
中对历史回执和当前版本测量的区分。
