# 复现：审一条 DeepSeek Harness 会话

这是 Xenon 能审的第四个外部 harness（前三个是 OpenHands、SWE-agent、Pi）。
和前三个不同，这里审的是一条**合成**的 DeepSeek Harness（DSH）会话——里面没有
任何真实用户、真实项目、真实路径，内容全部是编造的。但它的**格式**和 DSH
真实写盘的 `session.v4` 完全一致（`tool/call` + `tool/result` 记录、`session`
头、容器风格的 `/workspace` 路径），所以审计本身是真实的、确定性的。

> 为什么不直接用真实会话？真实会话含用户隐私。Xenon 对真实会话支持
> `--redact`（折叠 home 路径、外部路径显示为 `‹outside:…›`），但对外公开的
> 复现材料只用合成样本，避免任何真实数据出库。

## 案例是什么

一条合成 DSH 会话，接到「给 `src/util.py` 加 `multiply` 函数并加测试」的任务，
声称做了下面这些事：

| 结论 | 含义 | 这次是谁 |
|------|------|----------|
| `bound` | 日志说改，磁盘确实改了 | `src/util.py` |
| `bound` | 日志说改，磁盘确实改了 | `tests/test_util.py` |
| `contradicted` | 日志说写了，磁盘里没有 | `docs/NOTES.md` |
| `command` | 记录的命令声明 | `pytest -q` |
| `dropped` | 会话自己报告失败，不是声明 | `scratch/tmp.py` |

整体裁决是 `contradicted`：有一条声明工作区不给背书。这正好演示了
`audit-external` 的核心价值——不是「证明补丁对」，而是「把日志说的和磁盘实际
发生的对一遍，戳穿没落地的声明」。

这条合成日志同时覆盖了 DSH 适配器的四个要点：

1. **`tool/call` / `tool/result` 配对**。DSH 把工具调用写成 `tool/call`
   （`data.name` + `data.arguments`），结果写成 `tool/result`
   （`data.message.toolCallId` + `isError`）。
2. **失败调用不算声明**。`scratch/tmp.py` 那条 `write` 的 `tool/result` 带
   `isError=true`，被适配器丢弃——失败是「尝试」不是「声明」，不该制造假矛盾。
3. **容器挂载点映射**。日志头 `cwd` 是单段 POSIX 绝对路径 `/workspace`
   （容器挂载点），路径写成 `/workspace/src/util.py`。Xenon 认得它是挂载点
   而非「另一个目录」，把前缀映射回工作区相对路径再对账。
4. **命令声明**。`pwsh` 的 `command` 参数记为命令声明，与文件声明分开列。

## 一条命令复现

```bash
pip install xenon-harness        # 或 pip install -e .（在仓库根目录）
python docs/evidence/dsh-audit/run.py
```

脚本会：

1. 建一个临时 git 仓库，提交两个基线文件；
2. 把 `demo.patch`（日志声称落地的改动）打到工作区（**不 commit**，正是 agent
   提交前的状态）；
3. 跑 `xenon audit-external --agent deepseek-harness`，断言结论一致。

exit 0 即复现成功。预期输出（节选）：

```text
=== DeepSeek Harness audit reproduced ===
verdict:   contradicted

  bound         src/util.py
  bound         tests/test_util.py
  contradicted  docs/NOTES.md

PASS: reproduced (2 bound, 1 contradicted, 1 command, 1 dropped).
```

## 手动跑一遍（可选）

`run.py` 已经把上面的事做完了；想看每一步长什么样，可以手动来：

```bash
# 1. 建临时仓库，提交基线
git init /tmp/demo && cd /tmp/demo
mkdir -p src tests
printf 'def add(a, b):\n    return a + b\n' > src/util.py
printf 'from src.util import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n' > tests/test_util.py
git add -A && git commit -m base

# 2. 打上补丁（不 commit）
git apply /path/to/demo.patch

# 3. 对账
xenon audit-external demo.trajectory.jsonl \
  --workspace /tmp/demo \
  --base "$(git rev-parse HEAD)" \
  --agent deepseek-harness
```

## 文件清单

- `run.py` — 一键复现脚本（建仓 → 打补丁 → 审计 → 断言）
- `demo.trajectory.jsonl` — 合成 DSH `session.v4` 日志（`tool/call` /
  `tool/result` 事件，纯合成内容）
- `demo.patch` — 日志声称落地的补丁（`git diff` 标准格式）

## 诚实边界

1. **这条审计证明「改动落地」，不证明「改动正确」。** 三个文件里两个落地、
   一个没落地，`audit-external` 对的是「日志声称改过 ↔ 磁盘确有改动」，不对
   「改得对不对」。把 `bound` 读成「补丁正确」就是把审计用错了地方。

2. **日志是合成的，格式是真实的。** 这条轨迹的每一条记录、每一个内容都是我
   编的，不取自任何真实会话。但记录结构照搬 DSH 真实写盘的 `session.v4`（头部
   `version`/`id`/`createdAt`/`cwd`/`agentPreset`，`tool/call` 的 `data.name`/
   `data.arguments`/`data.callId`，`tool/result` 的 `data.message.toolCallId`/
   `isError`）。真实会话是 `.zstd` 压缩的 `session.v4.jsonl.zstd`，Xenon 直接读
   压缩形式（`compression.zstd` → `zstandard` → `zstd` 可执行文件三级回退），
   这里用纯文本 `.jsonl` 只为便于人肉审查。

3. **真实会话请用 `--redact`。** 拿自己的真实 DSH 会话做审计时，加 `--redact`
   把 home 路径折叠成 `~/…`、外部绝对路径显示为稳定的 `‹outside:xxxxxxxx›`，
   报告只留工作区相对路径。
