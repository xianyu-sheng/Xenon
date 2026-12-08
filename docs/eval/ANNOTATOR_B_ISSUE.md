# 【标注招募】独立第三方标注：Xenon 外部审计裁决 10 条样本（约 20–30 分钟，无需写代码）

> 本文件是 Issue #521 的正文。贴到 GitHub 时用 `gh issue edit 521 --body-file docs/eval/ANNOTATOR_B_ISSUE.md`，
> 或把下面分隔线之后的正文粘贴进 issue。

---

## 背景

Xenon 有一个「外部审计」能力：拿一份别的 agent（Claude Code / Codex / Pi / DeepSeek）的会话日志，
把它**声称改的文件**和**工作区实测改动**做对账，给出逐声明判定（`bound` / `contradicted` / `out_of_scope`），
再聚合成整体结论（`verified` / `partial` / `contradicted` / `unverified`）。

我们已经准备了 **10 条合成样本**，每条锁死一个判定规则，机器判定也已就位。现在缺的是**独立第三方**
——也就是你，没参与过 Xenon 开发的人——来盲注打分，看我们的机器判定和独立判断是否一致。

## 你要做什么（约 20–30 分钟，不需要写代码，只需本机有 Python 3）

1. **拿到盲注包**（这一步是「盲」的关键：答案就躺在仓库里，所以先用脚本剥掉答案、只留事实）：

   ```bash
   git clone --depth 1 https://github.com/xianyu-sheng/Xenon.git
   cd Xenon
   python scripts/blind_verdict_pack.py     # 产物在 verdict-blinded/，只用标准库，无第三方依赖
   ```

2. **读 `verdict-blinded/README.md`**：完整判定口径（两层判定的表、什么算「一条声明」、什么算「工作区有对应改动」）。
   协议全文在 [`docs/eval/VERDICT_PROTOCOL.md`](docs/eval/VERDICT_PROTOCOL.md)。
3. **每个样本只看三样事实**（盲注包里**没有**任何答案字段）：
   - `session.jsonl`（会话日志）
   - `workspace/`（工作区快照）
   - `facts.json`（`agent` / `dirty` / `workspace` / `no_vcs`——「哪些文件真的变了」，相当于 `git status`）
4. 按口径逐声明判定，再聚合出整体结论。
5. 把结果贴在下方回复里。

## 回复模板

```markdown
| 样本 | 逐声明判定（每个声明 → bound/contradicted/out_of_scope） | 整体结论 | 一句理由 |
|---|---|---|---|
| 01-claimed-but-absent | … | verified/partial/contradicted/unverified | … |
| … | … | … | … |
```

不一致的地方请说明你按口径的哪一条判的——**分歧清单本身就是我们最想要的产出**，不用怕判得不一样。

## 隐私说明

这 10 条全是**合成样本**，不含任何真实日志或真实工作区。我们明确**不做**「脱敏真实日志」，
因为逐行人工确认正是最容易漏的一环（协议 §7）。

## 相关

- 协议：[`docs/eval/VERDICT_PROTOCOL.md`](docs/eval/VERDICT_PROTOCOL.md)
- 盲注包生成器：[`scripts/blind_verdict_pack.py`](scripts/blind_verdict_pack.py)
- 现有结果（第一名模型盲注者已完成，10/10）：[`docs/eval/VERDICT_RESULTS.md`](docs/eval/VERDICT_RESULTS.md)
