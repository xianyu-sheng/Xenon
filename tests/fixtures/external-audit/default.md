# External Audit — `claude-code` · `session`

**⚠️ 部分声明获佐证；其余无法核验，或存在未声明的改动**

仅核对文件路径变化，未验证改动内容、命令执行或任务完成情况。

**工作区：** `/home/xenon461-demo/repo` · **基线：** `base123`
**日志声明：** 改动 2 个文件 · 命令 0 条；声明只是声明，不是证据。
**工作区实测：** 相对基线变动 1 个文件 · **HEAD** `head123`

## 已获工作区佐证（1）

- `src/MixedCase.py`

## 无法核验（1）

> 这些声明不在审计工作区内（或工作区没有 VCS），既不能证实也不能证伪；它们不计入「与工作区冲突」。

- `/opt/xenon461-private/outside.py` — 不在审计工作区内，无法核验

## 如何复现

- 会话日志：`session`
- 命令：`xenon audit-external session --base base123`

> 外部 agent 的日志只提供声明；事实来自 Xenon 自己观测的工作区。「工作区确有改动」证明改动落到了磁盘，不证明改动是否正确。
