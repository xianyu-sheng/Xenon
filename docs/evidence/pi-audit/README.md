# 复现：审一条真实的 Pi 会话

这是 Xenon 能审 **第三个外部 harness**（前两个是 OpenHands、SWE-agent）的
**完整复现材料**。目标不是「演示一个工具」，而是让你在自己机器上、用一条命令，
得到和我**完全相同**的结论——因为 `xenon audit-external` 不调模型、不要 key，
纯确定性，谁跑结果都一样。

## 案例是什么

- **会话**：`astropy__astropy-7746`（修 astropy 的 WCS 空数组变换报错）
- **轨迹**：来自公开数据集 [melissapan/harnesstax](https://huggingface.co/datasets/melissapan/harnesstax)
  （**CC-BY-4.0**，可商用、需署名；HuggingFace 不可达时可设 `HF_ENDPOINT=https://hf-mirror.com`）
- **基线**：`d5bd3f68bb6d5ce3a61bdce9883ee750d1afade5`（astropy 真实 commit）

这条日志里，Pi 的 `edit` 工具改了两个文件，都**落到了磁盘上**：

| 结论 | 含义 | 这次是谁 |
|------|------|----------|
| `bound` | 日志说改，磁盘确实改了 | `astropy/wcs/wcs.py` |
| `bound` | 日志说改，磁盘确实改了 | `astropy/wcs/tests/test_wcs.py` |

Pi 的格式有两点和 OpenHands / SWE-agent 不一样，也正是这份案例要证明 Xenon
能正确处理的地方：

1. **轨迹形状是 stdout 流**，不是 session 文件。harnesstax 存的是
   `agent/stdout.raw`——工具调用在 `tool_execution_start` 记录里（`toolName`
   + `args` 一次性给全），结果在 `tool_execution_end` 里（带 `isError`）。Xenon
   的 `pi` 适配器两种都读。
2. **路径是容器的绝对路径**。Pi 跑在 Docker 里，仓库挂在 `/testbed`，所以日志里
   写的是 `/testbed/astropy/wcs/wcs.py`。Xenon 认得「单段 POSIX 绝对路径 = 容器
   挂载点」，把它映射回工作区相对路径再对账——而不是当成「另一个目录」直接判
   不可核验。

## 一条命令复现

```bash
pip install xenon-harness        # 或 pip install -e .（在仓库根目录）
python docs/evidence/pi-audit/run.py
```

脚本会：

1. 拉取 astropy 到基线 commit（单 commit 浅拉取）；
2. 把模型的 patch 打到工作区（**不 commit**，正是 agent 提交前的状态）；
3. 跑 `xenon audit-external --agent pi`，断言结论一致。

exit 0 即复现成功。预期输出（节选）：

```text
=== Pi audit reproduced ===
verdict:   verified

  bound         astropy/wcs/tests/test_wcs.py
  bound         astropy/wcs/wcs.py

PASS: reproduced (2 bound, 0 contradicted, 0 out_of_scope).
```

## 手动跑一遍（可选）

`run.py` 已经把上面的事做完了；想看每一步长什么样，可以手动来：

```bash
# 1. 取 astropy 到基线
git init /tmp/astropy && cd /tmp/astropy
git remote add origin https://github.com/astropy/astropy
git fetch --depth 1 origin d5bd3f68bb6d5ce3a61bdce9883ee750d1afade5
git checkout --detach FETCH_HEAD

# 2. 打上模型的 patch（不 commit）
git apply /path/to/astropy__astropy-7746.patch

# 3. 对账
xenon audit-external astropy__astropy-7746.trajectory.jsonl \
  --workspace /tmp/astropy \
  --base d5bd3f68bb6d5ce3a61bdce9883ee750d1afade5 \
  --agent pi
```

会输出一段 markdown，其中：

```text
## 已获工作区佐证（2）
- `astropy/wcs/tests/test_wcs.py`
- `astropy/wcs/wcs.py`
```

## 文件清单

- `run.py` — 一键复现脚本（拉仓 → 打 patch → 审计 → 断言）
- `astropy__astropy-7746.trajectory.jsonl` — 原始轨迹（Pi 的 stdout 流，
  `tool_execution_start` / `tool_execution_end` 事件，约 313 KB）
- `astropy__astropy-7746.patch` — 模型最终 patch（`git diff` 标准格式）

## 诚实边界

1. **这份审计证明的是「改动落地」，不是「改动正确」。** 这条轨迹在 harnesstax
   里被标为 `unresolved`（score 0）——模型补丁打上后，astropy 的相关测试仍有
   失败。`audit-external` 对的是「日志声称改过 ↔ 磁盘确有改动」，不对「改得对
   不对」。把「verified」读成「补丁正确」就是把审计用错了地方。

2. **轨迹和 patch 的许可。** 轨迹与 patch 出自
   [melissapan/harnesstax](https://huggingface.co/datasets/melissapan/harnesstax)
   （CC-BY-4.0，允许个人与商用，需署名）；被审的仓库 astropy 是 BSD-3-Clause。
   harnesstax 的 benchmark 是 SWE-bench Lite，实例 `astropy__astropy-7746`。

3. **容器路径映射是启发式，不是猜测的通行证。** Xenon 只在日志的 `cwd` 是单段
   POSIX 绝对路径（`/testbed` 这类容器挂载点）时做映射，并明确把「这是挂载点
   不是另一个目录」写进结论；映射之后照样对账——该「冲突」的还是会判冲突，映射
   不是赦免。
