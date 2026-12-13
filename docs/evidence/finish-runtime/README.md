# 用安装后的 Xenon 复测任务收尾

基线为 `d73a29a`。本轮从源码构建 wheel，在仓库外分别运行两个独立安装的 Xenon。
同一份 [固定计划](plan.json) 驱动实际 CLI、文件写入、pytest、Git 和账本。
不调用模型，不需要 API Key，不模拟网关。脚本使用执行权限 bypass，
只在新建的临时仓库内运行此处的固定计划。复测前请检查计划内容。

| 输入 | 独立 pytest 退出码 | Xenon exec 退出码 | 证据 | 新提交 | 事件 | 编辑 / 测试工具调用 |
|---|---:|---:|---|---:|---:|---|
| add 返回 a + b | 0 | 0 | verified | 1 | 52 | 1 / 1 |
| add 返回 a - b | 1 | 0 | partial | 0 | 286 | 3 / 15 |

两个版本均得到[相同的摘要](results.jsonl)。两例均为 finalized、accepted=true，
因此需要同时看证据、测试结果和提交。失败案例每轮 5 次测试，修复预算耗尽后带缺口结束步骤，
随后两次重新规划，共 3 轮。工具调用次数不等于实际改写磁盘次数。用例没有测量模型修复能力。
回滚成功和回滚失败由 tests/kernel/test_plan_runtime.py 的替身覆盖，CLI 实验未触发回滚。

脚本检查工作区文件内容、Git HEAD、独立测试结果、账本哈希链和 CLI 回放。
trace_sha256 按顺序摘要事件类型、scope、kind、decision、status、to、工具名和工具状态。
它忽略时间、临时路径、提交 ID 等运行间变化的字段，不代表两份原始账本逐字相同。

## 复现

在 Linux 的仓库根目录运行。需要 Python 3.12、Git 和 uv。下列命令将基线源码从 Git 导出，
不切换当前分支。输出目录保留两份摘要，临时任务仓库由脚本自动清理。

```bash
set -eu
src="$PWD"
lab=$(mktemp -d)
mkdir "$lab/base"
git archive d73a29a | tar -x -C "$lab/base"
for rev in base current; do
    tree="$src"
    if [ "$rev" = base ]; then tree="$lab/base"; fi
    uv build --wheel "$tree" -o "$lab/$rev-wheel"
    uv venv --python 3.12 "$lab/$rev-env"
    py="$lab/$rev-env/bin/python"
    uv pip install --python "$py" "$lab/$rev-wheel/"*.whl pytest
    (cd "$lab" && "$py" "$src/docs/evidence/finish-runtime/run.py") > "$lab/$rev.jsonl"
done
diff -u "$lab/base.jsonl" "$lab/current.jsonl"
cat "$lab/current.jsonl"
```
