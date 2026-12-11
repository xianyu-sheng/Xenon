---
name: 报告一次「agent 谎报」（审计 case）
about: 用 xenon audit-external 抓到「agent 声明」与「磁盘实际改动」不一致的 case
title: "[Case] "
labels: case
---

感谢你提交一条真实的「声明 vs 工作区」不一致 case。每一条真实 case 都是对 Xenon 的贡献——它坐实了那句核心命题：**agent 的完成声明只是假设，是否成立要看能否绑定到具体证据**。

## 一句话结论

> 哪个 agent（Claude Code / Codex / DeepSeek Harness / Pi / 其他），它声称做了什么，实际磁盘上少了/多了什么。

## 复现命令

把你审这条日志用的命令贴上来（真实绝对路径请用占位符代替）：

```bash
xenon audit-external <会话日志.jsonl> --workspace <项目目录> --agent <name>
```

## 审计输出

贴 `--redact` 后的输出（`--redact` 会自动把报告里的绝对路径脱敏，可安全公开）：

```text
（在这里粘贴输出）
```

## 关键事实（选填，帮助复现）

- agent 与版本：
- 会话日志来源（本机路径 / 导出文件）：
- 基线（git commit，`git rev-parse HEAD`）：
- 声明了什么、实际没发生 / 多发生了什么：

## 隐私确认

- [ ] 已用 `--redact` 或手工移除 API Key、Token、个人路径等敏感信息
- [ ] 理解本 issue 公开可见

> 不需要贴完整会话日志，贴审计输出即可。如果你只记得现象、不确定怎么跑命令，也可以只描述「agent 说了什么、实际发生了什么」，我们来帮你复现。
