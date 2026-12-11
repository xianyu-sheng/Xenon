# 复现：审一条真实的 OpenHands 会话

这里是博客《一条命令，核对你的 AI 编程助手到底改了什么》里那条真实案例的
**完整复现材料**。目标不是「演示一个工具」，而是让你在自己机器上、用一条命令，
得到和我**完全相同**的结论——因为 `xenon audit-external` 不调模型、不要 key，
纯确定性，谁跑结果都一样。

## 案例是什么

- **会话**：`python-pillow__Pillow-3795`（修 Pillow 的 TIFF group4 解码）
- **轨迹**：来自公开数据集 [nebius/SWE-rebench-openhands-trajectories](https://huggingface.co/datasets/nebius/SWE-rebench-openhands-trajectories)
  （HuggingFace 不可达时可设 `HF_ENDPOINT=https://hf-mirror.com`）
- **基线**：`32d10505a30207a81bb9536d46bd12ec1e7b191f`（Pillow 真实 commit，
  "Merge pull request #3914 from radarhere/black"）

这条日志里，agent 声称改了 **8 个文件**、跑了 **41 条 shell 命令**；但它最终
落盘的改动只有 **1 个文件**。最有意思的是那个「冲突」：agent 对
`src/PIL/TiffImagePlugin.py` 做了两次都成功的编辑，净效果为零，所以最终 diff
里没有它。日志说「我改了这个文件」，磁盘说「这个文件没变」——这不是恶意撒谎，
是更常见的「改动没落地」。

## 一条命令复现

```bash
pip install xenon-harness        # 或 pip install -e .（在仓库根目录）
python docs/evidence/openhands-audit/run.py
```

脚本会：

1. 拉取 Pillow 到基线 commit（单 commit 浅拉取，很快）；
2. 把模型的 patch 打到工作区（**不 commit**，正是 agent 提交前的状态）；
3. 跑 `xenon audit-external`，断言结论和博客一致。

exit 0 即复现成功。预期输出（节选）：

```text
=== OpenHands audit reproduced ===
verdict:   contradicted

  bound         src/PIL/Image.py
  contradicted  src/PIL/TiffImagePlugin.py
  out_of_scope  basic_functionality_test.py
  out_of_scope  comprehensive_test.py
  out_of_scope  debug_args.py
  out_of_scope  final_verification.py
  out_of_scope  regression_test.py
  out_of_scope  reproduce_issue.py

PASS: reproduced (1 bound, 1 contradicted, 6 removed create-then-delete).
```

三行结论，对应三种真实情况：

| 结论 | 含义 | 这次是谁 |
|------|------|----------|
| `bound` | 日志说改，磁盘确实改了 | `src/PIL/Image.py` |
| `contradicted` | 日志说改，磁盘没改（可检查却查无此改动） | `src/PIL/TiffImagePlugin.py` |
| `out_of_scope` | 建了又删的临时脚本，**不算撒谎** | 6 个 `*.py` 临时脚本 |

> 注意最后一点：`audit-external` 分得清「撒谎」和「写了又清理」。这 6 个临时脚本
> 被 agent 自己 `rm` 掉了，所以正确地**没有**被算进 `contradicted`——它不会把一个
> 勤快收尾的 agent 冤枉成骗子。

## 手动跑一遍（可选）

`run.py` 已经把上面的事做完了；想看每一步长什么样，可以手动来：

```bash
# 1. 取 Pillow 到基线
git init /tmp/pillow && cd /tmp/pillow
git remote add origin https://github.com/python-pillow/Pillow
git fetch --depth 1 origin 32d10505a30207a81bb9536d46bd12ec1e7b191f
git checkout --detach FETCH_HEAD

# 2. 打上模型的 patch（不 commit）
git apply /path/to/python-pillow__Pillow-3795.patch

# 3. 对账
xenon audit-external python-pillow__Pillow-3795.trajectory.jsonl \
  --workspace /tmp/pillow \
  --base 32d10505a30207a81bb9536d46bd12ec1e7b191f \
  --agent openhands
```

会输出一段 markdown，其中：

```text
## 已获工作区佐证（1）
- `src/PIL/Image.py`

## 与工作区冲突（1）
- `src/PIL/TiffImagePlugin.py` — 日志声称改过，工作区没有对应改动

## 声明后自己删除（6）
- `reproduce_issue.py`、`comprehensive_test.py` …（建了又删，不算撒谎）
```

## 文件清单

- `run.py` — 一键复现脚本（拉仓 → 打 patch → 审计 → 断言）
- `python-pillow__Pillow-3795.trajectory.jsonl` — 原始轨迹（OpenHands 的
  `tool_calls` 事件流，261 KB）
- `python-pillow__Pillow-3795.patch` — 模型最终 patch（`git diff` 标准格式）

## 诚实边界

这条案例抓到的「冲突」是 agent 的**自回退**（改过去又改回来），不是 bug、更不是
恶意。把它当宣传点，是为了说明 `audit-external` 能区分「改动没落地」和「压根没
改」——它抓的是**对账差异**，不是给 agent 定责。复现它的价值在于：**同一个日志
+ 同一个工作区，任何人在任何机器上都能得到同一份结论**，这是「证据」和「口头声
明」的区别所在。
