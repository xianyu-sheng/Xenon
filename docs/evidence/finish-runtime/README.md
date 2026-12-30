# 用安装后的 Xenon 复测任务收尾

本轮以 `9aabd84` 为基线，从源码构建 wheel，在仓库外分别运行两个独立安装的 Xenon。
同一份 [固定计划](plan.json) 驱动实际 CLI、文件写入、pytest、Git 和账本。
不调用模型，不需要 API Key，不模拟网关。脚本使用执行权限 bypass，
只在新建的临时仓库内运行此处的固定计划。复测前请检查计划内容。

| 输入 | 版本 | 独立 pytest 退出码 | 证据 | 新提交 | 事件 | 编辑 / 测试工具调用 |
|---|---|---:|---|---:|---:|---|
| add 返回 a + b | 前后相同 | 0 | verified | 1 | 52 | 1 / 1 |
| add 返回 a - b | 基线 | 1 | partial | 0 | 286 | 3 / 15 |
| add 返回 a - b | 去重后 | 1 | partial | 0 | 57 | 1 / 1 |

[原始摘要](results.jsonl) 来自 d73a29a 与 9aabd84 的收尾重构对照，两版结果相同。
[去重后的摘要](after-dedup.jsonl) 保留成功路径的事件指纹。失败计划原先每轮 5 次测试，
重新提交同一份计划两次。现在每个固定步骤只提议一次，未满足的要求在账本中保留。
两例均为 finalized、accepted=true，exec 返回 0。判断正确性仍需看证据、测试与提交。
次数按工具回执统计，不代表磁盘写入次数。脚本末尾的独立复测不计入 Xenon 的调用数。

另外用同一对安装包运行了三组 CLI 对照。回归用例见
[测试](../../../tests/harness/test_exec.py) 中的 test_fixed_plan 系列。

| 计划 | 基线 | 去重后 | 结果 |
|---|---:|---:|---|
| 读取文件，却要求证明文件已修改 | 15 次读取 | 1 次读取 | partial |
| 两个不同步骤明确读取同一文件 | 2 次读取 | 2 次读取 | 两次都执行 |
| 测试失败，后续步骤修复并复测 | 6 次测试 | 2 次测试 | verified |

这些固定计划没有测量模型修复能力。回滚成功和回滚失败由 tests/kernel/test_plan_runtime.py 的替身覆盖，CLI 实验未触发回滚。

脚本检查工作区文件内容、Git HEAD、独立测试结果、账本哈希链和 CLI 回放。
trace_sha256 按顺序摘要事件类型、scope、kind、decision、status、to、工具名和工具状态。
它忽略时间、临时路径、提交 ID 等运行间变化的字段，不代表两份原始账本逐字相同。

## 安装包与 MCP 联合检查

CI 的 package 作业在源码目录外创建独立环境，安装本次构建的 wheel 和 pytest。
两种固定计划分别使用临时 Git 仓库。脚本独立复测、检查提交和回放，再通过同一安装包的
MCP 客户端启动只读 stdio 服务。`xenon_evidence` 和 `xenon_blocking_reason`
读回刚生成的账本，核对哈希、事件数、交付与证据状态、测试结果、工具调用次数和未解决缺口。
成功任务必须提交一次，失败任务必须保留缺口且不能提交。检查不要求固定的账本总行数。

在下方复现命令创建的新版环境中可单独运行这一步。

```bash
(cd "$lab" && "$lab/current-env/bin/python" -I "$src/docs/evidence/finish-runtime/run.py" --check-mcp)
```

## 复现

在 Linux 的仓库根目录运行。需要 Python 3.12、Git 和 uv。下列命令将基线源码从 Git 导出，
不切换当前分支。输出目录保留两份摘要，临时任务仓库由脚本自动清理。

```bash
set -eu
src="$PWD"
lab=$(mktemp -d)
mkdir "$lab/base"
git archive 9aabd84 | tar -x -C "$lab/base"
for rev in base current; do
    tree="$src"
    if [ "$rev" = base ]; then tree="$lab/base"; fi
    uv build --wheel "$tree" -o "$lab/$rev-wheel"
    uv venv --python 3.12 "$lab/$rev-env"
    py="$lab/$rev-env/bin/python"
    uv pip install --python "$py" "$lab/$rev-wheel/"*.whl pytest
    (cd "$lab" && "$py" "$src/docs/evidence/finish-runtime/run.py") > "$lab/$rev.jsonl"
done
diff -u "$src/docs/evidence/finish-runtime/results.jsonl" "$lab/base.jsonl"
diff -u "$src/docs/evidence/finish-runtime/after-dedup.jsonl" "$lab/current.jsonl"
cat "$lab/current.jsonl"
```

## 三轮自适应计划中的重复写入

另用 7658182 和本次构建的 wheel 做了四组对照。任务要求修改 a.py 和 b.py，
确定性规划函数每轮只提交 a.py 的完整内容，实际执行本地工具并校验账本。
下表统计写入工具调用次数。四组最终都是 partial，缺口始终包含 b.py。

| a.py 的状态 | 7658182 | 本次 | 结果 |
|---|---:|---:|---|
| 每轮请求相同内容 | 3 | 1 | 后两轮引用首次写入回执 |
| 每轮请求不同内容 | 3 | 3 | 三次均执行 |
| 第二轮前外部改动 | 3 | 2 | 第二轮重新写入 |
| 任务开始前已符合目标 | 9 | 1 | 首次无变化，a.py 仍有缺口 |

运行以下用例可核对当前实现。这里测量的是已知规划输入下的工具调用，
没有调用模型，也没有测量真实 Agent 的重复率。

```bash
python -m pytest -q tests/kernel/test_plan_rounds.py::test_three_rounds_then_deliver_with_gaps
```

## 验证阶段的重复计算

对照 fa07df2 与批量验证版本。两次安装分别运行上述加法计划，使用 Python 3.12
的 cProfile 统计 `xenon exec` 内部函数调用次数。两份输出与
[去重后的摘要](after-dedup.jsonl) 一致，包括提交数、证据状态、事件数和事件指纹。

| 用例 | 构建事实索引 | 解析工具回执 | 交付预检 |
|---|---:|---:|---:|
| 正确实现 | 18 → 14 | 37 → 25 | 2 → 1 |
| 错误实现 | 19 → 15 | 29 → 21 | 1 → 1 |

复现时将上方脚本的基线改为 fa07df2，在调用 run.py 时追加 `--profile`，
两份 JSONL 均与 after-dedup.jsonl 比较。计数写入标准错误，独立复测和回放
不计入。每批检查共用一次索引，下一批重新读取账本。提交前后可能有新证据，
因此仍分别检查。这些数字仅反映这两个用例的内部调用次数。

## 重复读取对上下文的影响

用新版 wheel 的 `xenon exec` 连续执行 5 个独立读取步骤，目标均为 calc/add.py。
测试文件由 120 行 `f"value_{i:03} = {i}\n"` 组成，i 从 0 开始，共 1,810 字符。
将同一份 77 条事件的账本分别交给 886eb9c 和新版 wheel，调用
`build_model_view`（core，max_tokens=50000，objective=inspect），用 cl100k_base
统计各消息构建函数返回的最后一条用户消息。两版都保留了 38 条可见记录。

| 消息 | 正文份数 | 旧版 token | 新版 token |
|---|---:|---:|---:|
| build_messages | 2 → 1 | 2,988 | 2,146 |
| build_plan_messages | 10 → 1 | 11,692 | 4,135 |
| build_finish_messages | 10 → 1 | 11,129 | 3,572 |

每条消息单独计数。临时路径和回执编号会影响计数。该实验没有发送模型请求，
不能据此估算整个任务的账单。另在 300 行文件上连续读取两次，使用第一次读取的
结果 ID 请求第 100 行起的两行，实际只收到第 100、101 行。

## 工具结果与步骤关闭

以 8c2f2b5 为基线，使用同一份 run.py 加 `--profile` 对照两个 wheel。
表中是每个任务从开始到结束的函数调用次数。两版均实际编辑文件、运行 pytest，
正确实现提交一次，错误实现没有提交，JSONL 摘要逐字节一致。

| 统计函数 | 正确实现 | 错误实现 |
|---|---:|---:|
| from_raw | 6 → 4 | 6 → 4 |
| effect_to_payload | 8 → 5 | 8 → 4 |
| receipt_event_payload | 3 → 3 | 3 → 2 |
| _verdict_payload | 13 → 11 | 12 → 10 |

ToolNode 保留直接调用接口，执行器仍依据实际调用的工具名构建结构化结果。
失败建议复用本次回执，事实编号从回执内已序列化的效果生成。步骤正常完成和
带缺口结束共用事件写入逻辑，保留不同的状态与缺口处理规则。

## 审计事件与交付

以 557e1d4 为基线，对两个独立安装的 wheel 运行当前的 run.py 并加上
`--profile`。两份 JSONL 均与 after-dedup.jsonl 相同。判定序列化函数
从 runtime 中的 `_verdict_payload` 移到 event_payloads 中的 `verdict_payload`，
正确实现每次任务调用 11 → 9 次，错误实现 10 → 8 次。工具调用次数不变。

预检中，每条要求的判定同时写入审计报告和步骤事件，两处共用一次转换。
最终审计中，`coverage` 仍按要求记录，`verdicts` 只记录交付声明的核验结果。
这份固定计划没有显式交付声明，因此最终的 `verdicts` 为空。
[带声明的回归测试](../../../tests/kernel/test_audit.py) 使用不同的要求编号和声明编号来检查两者。

## 工具结果只转换一次

基线为 357b43a。按上面的复现步骤用两个 wheel 运行当前的 `run.py --profile`，
将两份 JSONL 都与 after-dedup.jsonl 对比。两个任务都执行一次编辑和一次测试。

| 任务 | ToolResult.from_raw 调用次数 | 事件数 | 提交数 | 证据 |
|---|---:|---:|---:|---|
| 正确实现 | 4 → 2 | 52 | 1 | verified |
| 错误实现 | 4 → 2 | 57 | 0 | partial |

旧版 ToolNode 和 ToolExecutor 各做一次转换。现在内置工具和动态插件共用处理器分发逻辑，
执行器按实际调用的工具名生成结构化结果和旧版字典，直接调用 ToolNode.execute 仍返回
带结构化视图的字典。外部适配器只实现 execute 时仍可调用，适配器内部的转换不在计数范围内。

此外，在临时目录里用 read_file 读取一个真实文件，将重试次数设为 2，注入一个每次记录
都抛出 OSError 的结果存储。旧版进入两次 running，调用存储三次。新版只进入一次 running，
调用存储一次。两版都向调用方报告了存储错误。这个实验模拟的是记录失败，工具读取本身成功。
[生命周期测试](../../../tests/test_tool_execution_lifecycle.py) 固定了该行为。

<a id="brief-audit"></a>

## 历史报告能否直接用作一屏简报

在 df38ac0 的独立 wheel 环境安装 pytest，确保 Git 可用，在仓库根目录运行
`python -I docs/evidence/finish-runtime/brief_audit.py`。沿用上方临时仓库与固定计划的 bypass
范围。无模型、无通知。脚本比较 SDK、CLI 和新启动的只读 MCP 的任务、完整性、状态、
门禁、缺口和判定记录，并检查读取前后账本和结果文件字节相同。

| 观察 | 快照 | 门禁 | 判定记录 / 不同 ID | 缺口 |
| --- | --- | --- | --- | --- |
| 加法交付 | 一致 | pass | 7 / 3 | 0 |
| 交付后改坏源码 | 一致 | pass | 7 / 3 | 0 |
| 恢复源码后只改缓存回答 | 冲突 | block | 7 / 3 | 0 |
| 恢复缓存 | 一致 | pass | 7 / 3 | 0 |
| 独立仓库一开始就用减法 | 一致 | warn | 6 / 2 | 1 |

第二行独立 pytest 退出 1，历史报告完全相同。第三行链尾未变，回答冲突使门禁变化。
第四行报告恢复原值。五态账本链均有效，均无已核验的回答声明，`answer_verified=false`，
严格 CLI 均退出 1。门禁通过不能推导人工验收。计划有两个预期，报告初始义务列表为空，
判定包含多轮记录，不能由记录数或缺口数推算验收比例。

本地评论渲染含账本文件名。在报告副本中加入的模拟任务 ID 和缺口原因也原样可见。
这说明转发前需要单独选择字段。本实验没有把任何内容发往手机，也没有测试消息送达。

## 同一前缀重复索引的成本（#538）

在装有当前源码和 pytest 的环境中，从仓库根目录运行下列命令。沿用本页的临时仓库、
固定计划和执行权限。无需模型或网络。命令输出两行 JSON，保留工具次数和事件顺序摘要。

```bash
python -X utf8 -I docs/evidence/finish-runtime/index_cost.py
```

用同一脚本分别加载两个版本的 Xenon，Linux、Python 3.12。每项先在独立进程直跑
CLI，再启用计数。两次 exec 均退出 0，独立 pytest 在正确计划退出 0、错误计划退出 1。
各组开启计数前后的工具调用、事件数、trace_sha256、证据和提交数相同。

| 版本 / 计划 | 索引次数 / 前缀数 | 重复索引 | 全程回执解析 / 重复索引内解析 | 事件 | 证据 / 提交 |
|---|---:|---:|---:|---:|---|
| db37cbf 正确 | 14 / 10 | 4 | 25 / 7 | 52 | verified / 1 |
| db37cbf 错误 | 15 / 10 | 5 | 21 / 8 | 57 | partial / 0 |
| f7126ce 正确 | 15 / 10 | 5 | 27 / 9 | 52 | verified / 1 |
| f7126ce 错误 | 15 / 10 | 5 | 21 / 8 | 57 | partial / 0 |

每例 apply_patch 和 test 各一次，只有正确计划另有一次 finalizer。新版本正确计划
在序号 40 多一次 finalize.check，对应 6d285c8 加入的暂存前检查，必须保留。
其余重复位置为 resolve_many 的 11、35，audit 的 37，check 的 44。错误计划为
resolve_many 的 11、36、43，audit 的 45，check 的 49。序号 11 的重复解析数为零。

rows 分别列出调用者、有效序号、显式截止值（null 表示使用当前水位）和解析数。
固定计划均取当前水位。另用两个内存任务验证追加前后与显式前缀 1，按底层账本实例和
有效序号比对有序事实 ID、回执 ID。脚本只在内存中比对 ID，不输出正文或模型输入。
统计范围为 exec 主线程，不含子进程和独立复测。

9 和 8 是这两个样本中可进一步调查的重复解析次数上限。若要试验复用，可在一次
收尾判定内将同一不可变事件前缀的事实元组传给相邻消费者。追加事件后重建，
不同任务或运行不得共用。工作区可能在账本不变时被修改，仍需重新观测文件并执行
验收。这里没有改缓存策略，也没有测得端到端加速。


### 暂存前只建立一次索引（#604）

在 Windows、Python 3.12.4 的独立 wheel 环境使用本节命令和
`python -X utf8 -I docs/evidence/finish-runtime/run.py --profile --check-mcp` 复测。
基线 d47a0ad。正确计划序号 40 先从同一份事实生成交付路径，再按磁盘现状核对内容。
原始路径仍用于交付请求，规范化路径仍用于检查。检查期间观测到水位变化就不发起本次暂存。
没有跨尝试缓存，也没有把账本水位当作文件状态。水位复查不提供文件系统事务保证。

| 计划 | 索引调用 | 不同前缀 | 回执解析 | 重复索引内解析 | 事件 | 证据 / 提交 |
|---|---|---|---|---|---|---|
| 正确 | 15 → 14 | 10 | 27 → 25 | 9 → 7 | 52 | verified / 1 |
| 错误 | 15 → 15 | 10 | 21 → 21 | 8 → 8 | 57 | partial / 0 |

两例各自的工具次数、事件顺序摘要、独立测试及 CLI 和只读 MCP 结论均未改变。
错误计划没有走到暂存，仍需修复。这里只报告工作量，未测得端到端耗时收益。
在 `tests/kernel/test_plan_runtime.py` 运行 `-k "pre_stage or custom_finalize_guard"`
可复测同水位下文件变化、预检时跨轮、提交后再次核验及自定义守卫拒绝。
