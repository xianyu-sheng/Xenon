# 第二个数据点：审一个别人的仓库

日期：2026-12-01（计划 B2）。目的：一个项目上调出来的适配器，在另一个项目上会不会开始误报。

## 选材料

扫了 `~/.pi/agent/sessions/` 里所有 Pi 会话，按「会话声明的工作区」分组：

| 会话数 | 工作区 | 有 git？ |
|---|---|---|
| 26 | `C:\Users\Administrator` | ❌ |
| 4 | `D:\` | ❌ |
| 其余 | 临时目录 | ❌ |

**没有一场会话是在自己的仓库根目录里跑的**——它们都从 home/盘根启动，用绝对路径改文件。
所以「第二个数据点」不能按 cwd 找，只能按**声明落在哪个仓库**找:

| 写入声明的仓库 | 条数 |
|---|---|
| `D:\Xenon`（自己） | 758 |
| **`D:\smartbench-work\SmartBench`** | **158** |
| `D:\mybook-repo` | 59 |

选 SmartBench：一个和 Xenon 无关的 git 仓库，158 条写入声明，会话 8.6MB。

## 审计结果

```bash
xenon audit-external <2026-10-15T09-42-53 会话> \
  --workspace D:/smartbench-work/SmartBench --base 40776a3
```

```text
⚠️ 部分声明获佐证；其余无法核验，或存在未声明的改动
**⚠️ 日志说的是另一个目录：** `C:\Users\Administrator`
改动声明 142 个文件 · 命令 1062 条 · 工作区实测变动 115 个文件

已获工作区佐证（83） · 声明后自己删除（1） · 无法核验（58） · 有改动但无人声明（32）
```

**0 条「与工作区冲突」。** 也就是说：在别人的仓库上，它没有指控任何一条。

### 58 条「无法核验」是真的在外面

样例：`D:\smartbench-work\EVAL_REPORT.md`、`D:\smartbench-work\issues\issue-1-…md`。
它们全在 `D:\smartbench-work\` ——**仓库的父目录**，不是仓库里。审计指向仓库根，
把这些判成「不在审计工作区内」是对的。

由此暴露一个已知限制：**嵌套树无法用单一工作区审计**（仓库 + 仓库外的脚本/文档）。
这不改代码，记在这里。

### 32 条「无人声明」：26 条其实被命令提到过

这是这轮最值得的一处。那 32 个文件里大多数是：

```
benchmarks/negative/command_injection/python_constant_command/main.py
benchmarks/negative/resource_lifecycle/go_defer_cleanup/main.go
…
```

日志里一次 `write` 都没提它们——但有一行 bash：

```
python -m smartbench benchmark run --manifest benchmarks/negative/manifest.yaml --output …
```

**命令能写文件。** 会话跑了生成器，生成器写了这些文件；报告却说「有改动但无人声明」。

同一个形状在本会话（审自己）里也出现过：5 条 unclaimed，来自我用 bash heredoc 打补丁。
两处观察、同一原因 → 可以动手。

## 修法：按「日志有没有出现过这个路径」分桶

- **命令里出现过（N）**——命令文本包含这个路径，或它的某个 ≥2 段上级目录。
  语义：*这个路径在日志里被说出来过*，可能是命令写的，**仍未核实**。
- **命令里没有出现（M）**——路径文本没出现在任何命令里。

字符串包含，不推断意图。第一版我写成「日志完全没有提及」，实测打脸：
`scripts/generate_sample_report.py` 落在第二桶，但 `generate_sample_report` 在日志里出现 2 次
（只是没带路径）。所以标题改成**实际检查过的东西**：「命令里出现过」/「命令里没有出现」。

修后同一份日志：

```text
### 命令里出现过（26）——可能是命令写入的，仍未核实
### 命令里没有出现（6）——这条路径的文本没出现在任何命令里
```

那 6 条（`smartbench/reporting/html.py` 等）确实找不到路径文本；它们来自这一场跨度内的
提交（`feat(report): single-file HTML report…`），但没有 `write`/`edit`、也没被任何命令点名。
**这才是外部审计真正想抓的形状**：既没声明、也没在命令里出现过。它现在单独列出来了。

## 一句话

第二个数据点给出的答案是：**假阳性为 0**；但它同时暴露出报告用词过头——「没人提到」
把「命令写过」也算进去了。修法不是加判断，而是**把检查手段说清楚**。
