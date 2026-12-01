# 从零装到第一次交付（2026-12-01）

目的：给「首装 → 首个交付 < 5 分钟」一个真实的起点数字，并把摩擦点全找出来。

环境：Windows 11 · Git-Bash · Python 3.12.4 · pytest 从清华镜像装 · wheel 由 `uv build` 从当前 main 构建

## 1. 装

```
$ python -m venv venv                                  # 8s
$ venv/Scripts/python.exe -m pip install xenon_harness-1.1.1-py3-none-any.whl
Successfully installed ... xenon-harness-1.1.1         # 27s（19 个依赖）
$ xenon --version
xenon 1.1.1                                            # 0s
```

**35 秒到「装好了」。**

## 2. 第一次交付（用一个确定性 plan，不花模型钱）

工作区：一个 `add()` 写错的小仓库（`git init` + 一次 baseline commit）。

```
$ xenon exec --plan plan.json --workspace . --permission bypass --output result.json
[Tracker] apply_patch -> 成功
[Tracker] test -> 成功: 1 passed in 0.01s
finalized evidence=verified sha=0a57fe1 gaps=0 ledger=../ledgers3/task-14b92f44a1dd.jsonl
                                                       # 2s
$ xenon replay ../ledgers3/task-14b92f44a1dd.jsonl --why
结论      已交付 · evidence=verified · phase=finalized
决定性事实 无（没有失败回执、被拒策略或未兑现的债）
依据      0/0 条声明有回执 · 1 个文件被核实（calc/add.py）

$ git log --oneline -1
0a57fe1 xenon: fix add() so the test passes
$ git show --stat --oneline HEAD
 calc/add.py | 2 +-
```

**总计 37 秒**（venv 8 + 装 27 + 版本 0 + 交付 2），一次真实提交、`evidence=verified`。

## 3. 但按文档走，会先撞两次墙（这才是这次记录的价值）

`docs/reference/HARNESS.md` 原来的例子是：

```bash
xenon exec --plan plan.json --workspace . --output result.json
```

默认权限 `auto-edit`，于是：

```
结论      未交付 · evidence=- · phase=blocked
原因      verify requires a grant（范围：verify）
     27  policy_decision  veto: verify requires a grant（范围：verify, python -m pytest tests/test_add.py -q）
```

换成 `--permission scoped` 早一步停：

```
原因      scoped mode: write requires approval（范围：edit）
```

**根因**：headless 没有审批通道，而 `auto-edit` 不允许 `verify`、`scoped` 不允许 `write`。
只有 `bypass` 能走通——所以「照着文档第一次跑」得到的是 `blocked`，而错误里说的 `grant`
在这个模式下没人能批准。

**已修**：文档现在直接写 `--permission bypass`，并解释为什么是它、以及这是一个值得明确打出来的信任授予。

**未修（另开 issue）**：`--plan` 的授权本可以从计划本身派生——计划由人写，且逐条声明了
capability 与 target，那里就是授权边界。现在它靠 `bypass` 全有或全无，粒度不对。

## 4. 其他摩擦点（记录，不一定改）

| 现象 | 影响 | 建议 |
| --- | --- | --- |
| GitHub Release 直链下载被代理重置（国内网络）3 次全失败，39s 白等 | 文档里的安装命令在国内大概率起不来 | 发布到 PyPI；README 给镜像友好的命令 |
| `.venv` 由 uv 建、没有 pip；`python -m build` 不可用，只能用 `uv build` | 只影响开发者，不影响用户 | 无需改 |
| `xenon exec` 的 `--output result.json` 把文件写进工作区，可能被当成未声明改动 | 极端情况下影响下一次审计 | 文档建议输出到工作区外 |
