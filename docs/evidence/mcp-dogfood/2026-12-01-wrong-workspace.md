# 审错目录：一次「能力早就有」的发现

日期：2026-12-01。这是 A1 计划的实测记录，也是**计划前提被证伪**的记录。

---

## 开工前先验证，结果计划写错了

计划里 A1 写的是「MCP 里没有外部会话审计，只有审账本的 `xenon_audit`」。
动手前跑了一次真实调用：

```
tools/call xenon_audit {"transcript": "C:\\Users\\Administrator\\.pi\\agent\\sessions\\--D----\\…jsonl", "base": "178012c"}
→ status: partial · agent: pi · notes: [codemode ×59 …]
```

它**本来就能**读任意绝对路径的会话日志，和 CLI 共用 `external.audit()`。

教训：能力缺口要先实测再写进计划，否则会去「新增」一个已经存在的功能。
更讽刺的是：这正是 `xenon_audit` 存在的理由——不要相信一句话，去看磁盘。

## 真正的问题一：工具描述在撒谎

```json
"description": "Audit another agent's Claude Code transcript against a workspace."
```

支持四种格式（claude-code / codex / deepseek-harness / pi），最常用的场景是**审自己**
这一场会话。模型读这张工具表，只会以为它能读 Claude Code——于是这个能力在我手里
躺了一整天没被用上（我一直在用 CLI）。

已改：描述列全四种格式，点名「other agent's, or your own」，并把三类不判定的情况
（工作区外、脚本沙箱内、日志声明了另一个目录）写进去。

## 真正的问题二：审错目录会把结论变成指控

拿 35MB、另一个项目的 Pi 日志，配 `--workspace D:/Xenon`：

```text
# External Audit — `pi` · `2026-10-25T0`
❌ 声明与工作区冲突          ← 修前
**日志声明：** 改动 247 个文件 · 命令 6931 条
**工作区实测：** 相对基线变动 955 个文件
```

247 条里有一部分「获佐证」——因为 `README.md` 这种名字在任何仓库里都存在；
其余全判「冲突」。**两个数字都是目录不对的产物**：同名巧合被当证据，不同名的被当撒谎。

日志头里其实写了它自己在哪：

```
{"type": "session", "version": 3, "cwd": "C:\\Users\\Administrator", …}
```

四种格式都记（Pi / DSH 在头部，Claude Code 每条记录，Codex 在 `session_meta.payload`），
但审计从来没读过它。

## 修法

1. `_declared_workspace()`：读日志声明的目录，跳过占位符（Codex 样本里是 `<WORKSPACE>`）。
2. 与 `--workspace` 不一致时：**一条都不判**。不是「冲突」，也不是「佐证」——
   同名匹配同样是巧合。全部 `unverifiable`，理由写进 `notes`，
   机读字段 `limits.workspace_mismatch` / `limits.declared_workspace`。
3. 报告顶部单独一行：`⚠️ 日志说的是另一个目录： C:\Users\Administrator`，
   位置在「改动 247 个文件」**之上**——先看到计数的人会相信它。

修后，同一份日志、同样的参数：

```text
⚖️ 没有可核实的声明              ← unverified
**⚠️ 日志说的是另一个目录：** `C:\Users\Administrator`
**日志声明：** 改动 247 个文件 · 命令 6931 条
0 条佐证 · 0 条冲突 · 247 条无法核验
```

## 附带的两个数字

- **35MB / 6931 条命令 / 247 个文件声明 → 1.7 秒**。原来担心的大日志性能问题不存在，
  所以「加大小上限」这件事没有理由现在做。
- 12 条预注册判定样本（#464）里有 7 条因为这个改动失败——不是判定变了，是
  **测试脚手架把样本复制到 tmp 后没重写头部 `cwd`**，副本成了「在别的目录跑过的会话」。
  修在脚手架里，`expected.json` 一个字没改。

## 这说明什么

外部审计最危险的不是漏判，是**在错误的坐标系里自信地判**。今天的两个 bug 形状完全相同：

| 场景 | 错的原因 | 错的表现 |
|---|---|---|
| Pi 日志被当成 DSH | 格式嗅探太松 | 0 条声明 → 30 个文件「无人声明」 |
| 审错目录 | 没读日志声明的 cwd | 247 条声明 → 一半「佐证」一半「撒谎」 |

两次都是「坐标系错了」，而不是「判断逻辑错了」。所以防线应该建在**开工前**：
先确认「我在读的是谁、它在哪个目录里跑」，再谈判定。
