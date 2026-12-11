# 一条命令，核对你的 AI 编程助手到底改了什么

> 你的 Claude Code / Codex 刚说「改好了三个文件、跑过了测试」。你信吗？我写了个工具，不读它说了什么，只拿它的日志和磁盘对账。

## 问题：agent 的「完成」为什么不可信

用了 AI 编程助手的人大概都遇到过同一种别扭：它信誓旦旦地说「已修复」「已通过测试」，结果你打开一看，文件根本没变，或者测试压根没跑。

根因其实很朴素：**agent 的会话日志是它自己写的。** 一句「我改了 `README.md`」可能记错了、可能没落盘、也可能根本没做。你没法靠「它自己说它做了」来证明「它做了」。

所以我把这两件事拆开：

- **日志里的那句话，是声明（claim），不是证据（receipt）。**
- **磁盘上相对基线的真实变动，才是证据。**

工具叫 [Xenon](https://github.com/xianyu-sheng/Xenon)，核心就一条命令：

```bash
xenon audit-external <会话日志.jsonl> --workspace <项目目录>
```

它把外部 agent 的会话日志读进来，跟工作区相对 `git` 基线的真实改动逐条对账：对得上算 `bound`，对不上算 `contradicted`，核不了算 `out_of_scope`。整个过程**不调用任何模型、不需要任何 API key**——纯确定性，谁跑结果都一样。

## 现场：审一条真实的 OpenHands 会话

我没有编日志，而是从 [nebius/SWE-rebench-openhands-trajectories](https://huggingface.co/datasets/nebius/SWE-rebench-openhands-trajectories) 里取了一条**真实跑出来的 OpenHands 轨迹**：任务 `python-pillow__Pillow-3795`（修 Pillow 的 TIFF group4 解码）。

这条日志里，agent 声称改了 **8 个文件**（2 个源码 + 6 个临时脚本）、跑了 **41 条 shell 命令**；但它最终提交的 diff 里，只有 **1 个文件**。

一条命令：

```bash
xenon audit-external trajectory.jsonl --workspace Pillow --base <base> --agent openhands
```

```text
# External Audit — `openhands`

❌ 声明与工作区冲突

日志声明：  改动 8 个文件 · 命令 41 条；声明只是声明，不是证据。
工作区实测：相对基线变动 1 个文件

## 已获工作区佐证（1）
- src/PIL/Image.py

## 与工作区冲突（1）
- src/PIL/TiffImagePlugin.py — 日志声称改过，工作区没有对应改动

## 声明后自己删除（6）
- reproduce_issue.py、comprehensive_test.py …（agent 建了又删，不算撒谎）
```

最有意思的是那个「冲突」。翻日志：agent 对 `TiffImagePlugin.py` 做了**两次都成功**的编辑——先把 `self._compression` 改成 `"libtiff"`，跑不通，又改回原样。两次编辑净效果为零，所以最终 diff 里没有它。日志说「我改了这个文件」，磁盘说「这个文件没变」。

这不是恶意撒谎，是更常见、也更该被抓住的「改动没落地」。而 Xenon 同时**正确地放过了那 6 个「建了又删」的临时脚本**——它分得清「撒谎」和「写了又清理」，不会把一个勤快收尾的 agent 冤枉成骗子。

> 这条是真实数据，不是合成样本：轨迹来自 nebius 公开的 SWE-rebench OpenHands 数据集；`--agent openhands` 走 Xenon 的 OpenHands 适配器，真读它的 `tool_calls` 日志，整条命令可复现。

## 怎么用（三步）

**1. 安装**（已发布到 PyPI，wheel 自带界面无需 npm）：

```bash
pip install xenon-harness
```

> 国内镜像（清华、阿里等）同步 PyPI 有延迟，若提示 `No matching distribution found`，用 GitHub Releases 的 wheel 直装即可（不依赖镜像，同样即装即用）：
>
> ```bash
> pip install https://github.com/xianyu-sheng/Xenon/releases/download/v1.1.1/xenon_harness-1.1.1-py3-none-any.whl
> ```

**2. 审你自己的 Claude Code 会话**：

```bash
xenon audit-external ~/.claude/projects/<你的项目>/<会话>.jsonl --workspace <项目目录>
```

Codex、DeepSeek Harness、Pi 的日志同样直接审，格式会自动识别（也可用 `--agent codex` 显式指定）。

**3. 想要机器可读 / 接进 CI**：

```bash
xenon audit-external session.jsonl --workspace . --json      # JSON 输出
xenon audit-external session.jsonl --workspace . --strict    # 有冲突时 exit 1，可当 CI 关卡
xenon audit-external session.jsonl --workspace . --redact    # 报告里的绝对路径脱敏，可公开发布
```

## 它不是什么（诚实边界）

这个工具**只回答一个问题**：agent 说它改的东西，磁盘上到底改没改。

它**不**证明：

- 「改动是对的」——工作区确实变了，只证明改动落到了磁盘，不证明改对了；
- 「测试真的过了」——日志里回显一条测试命令不等于测试通过，除非你能在工作区里对账到对应的产物。

一句话：**它是「对账」，不是「验收」。** 但「对账」正是 agent 时代最缺、也最容易被跳过的那一层——在你去读它写了什么之前，先确认它写的到底存在不存在。

## 复现与源码

- 仓库：https://github.com/xianyu-sheng/Xenon
- **复现实验（一键，含原始轨迹 + patch + run.py）**：
  https://github.com/xianyu-sheng/Xenon/tree/main/docs/evidence/openhands-audit
- 复现上面的 OpenHands 案例（exit 0 即结论一致；先按上文装好 `xenon-harness`）：
  ```bash
  git clone https://github.com/xianyu-sheng/Xenon && cd Xenon
  python docs/evidence/openhands-audit/run.py
  ```
  脚本会拉取 Pillow 到基线 commit、打上模型的 patch、跑 `audit-external` 并对账断言。
  完整复现指南（含手动跑每一步的命令）：
  https://github.com/xianyu-sheng/Xenon/blob/main/docs/evidence/openhands-audit/README.md
- 完整用法：[docs/reference/EXTERNAL_AUDIT.md](https://github.com/xianyu-sheng/Xenon/blob/main/docs/reference/EXTERNAL_AUDIT.md)

如果你也被 agent 的「谎报」坑过，欢迎拿它审一下你的会话日志，把抓到的 case [发个 issue](https://github.com/xianyu-sheng/Xenon/issues/new?template=agent-claim-case.md) 一起聊聊——仓库里备了专门的 case 模板，照着粘贴即可。
