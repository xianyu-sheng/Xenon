# Xenon 1.2 — 只有三件事，以及一份「不做清单」

> 这里保留 1.2 的历史目标。当前执行顺序和验收条件见[验证计划](design/verification-plan.md#current-milestone)。

> 这份文件的作用不是列计划，而是**挡住新计划**。每次想加一条，先回来读第三节。

## 一、北星

> **每一轮执行，都能用一条命令复现「它做了什么、凭什么算数、为什么没交付」。**

其余一切——面板、Skill、MCP 生态、评测数字——都是这句话的展示层，不是新目标。
判断标准很硬：**说不清它对应账本里哪条事件的，就不是 1.2 的事。**

## 二、1.2 只做三件事（按顺序）

| # | 产出 | 完成的样子 | Issue |
|---|---|---|---|
| 1 | **一条命令复现「为什么没交付」** ✅ 2026-11-30 | `xenon replay <ledger> --why` 首屏给出结论 + ≤5 条决定性事实；离线可跑；真实账本记录见 `docs/evidence/replay-why/` | #456 |
| 2 | **首装到首个交付 < 5 分钟** | 干净机器 `pip install` → 第一个真实任务 finalized，全程一份新鲜 transcript | #393（第 1 条） |
| 3 | **内核硬化与清理** ✅ 2026-12-01 | 只有一个真相源；表面不增只减；第五节清单执行完 | 见第五节 |

**评测数字（#425，SWE-bench 重跑）排在 1.2 之后。** 理由：数字是「证明这套内核」，
只有内核与分发都稳了才值得花钱跑；现在跑，下一版还要再跑一次。

## 三、三条否决规则（对所有新 issue / PR 生效）

1. **能被账本解释**：功能必须能指向账本里的某条事件/回执。指不出来 = 新的真相源 = 不许进。
2. **不许有第二个真相**：面板里算一遍、内核里再算一遍，是最常见的重复实现（#441 就是）。
   过滤/排序/判定只能有一处实现，其他地方调用它。
3. **加一个表面，退役一个表面**（或写清悬崖日）：命令、面板、工具、文档都算表面。
   没有退役计划的新表面，一律先打 `needs-design`。

## 四、不做清单（1.2 期间）

| 不做 | 为什么 | 去哪了 |
|---|---|---|
| 新的 dashboard 面板 / 可视化 | 现有四个已经足够讲故事；再加是自娱 | — |
| 新的 REPL 子命令 | 18 个命令组已超记忆量 | — |
| `/chain` 观测面（含 `--focus` 过滤） | 属「再加一个表面」，让位给 #456 | #447（1.3，#448 已并入并关闭） |
| MCP 会话级摘要工具 | 是**更多输出**，不是**更可信**；还没有真使用者 | #450（1.3，`needs-design`） |
| Docker / WSL 真实隔离记录 | 等一台有 Docker 或 WSL 发行版的机器 | #430（1.3） |
| SWE-bench 重跑 | 放最后；见第二节 | #425（1.3） |
| 语义教训 / 跨项目记忆 | 提案必须来自 harness 判定，先有可证伪条件 | #424（1.3） |

## 五、1.2 的清理清单（可以随时做，不需要设计）

- [x] `e2e_scratch/` 27 个已提交文件移出版本控制 + `.gitignore`（2026-11-30）
- [x] CONTRIBUTING 增加「dogfood 产物不得进 `main`」
- [x] 44 篇 docs 收敛为 6 个入口概念 + `reference/` `eval/` `notes/` 三组（2026-11-30，`docs/README.md` 是索引）
- [x] legacy 9 个工具规格（2026-12-06 确认，实为 7 个）：确认是「兼容旧配置」——`LEGACY_SPECS`（7 个：read_file/search_files/write_file/edit_file/run_tests/git/command）经 `build_catalog("legacy")` + `tool_profiles.resolve_tool_profile` 未识别回退 `"legacy"` 仍是活跃向后兼容面，**保留**；已写进 `docs/EXTENDING.md` §6
- [x] `xenon/frontend/` 与 `frontend/` 的关系在 ARCHITECTURE 里写清楚（哪个是源码，哪个是产物）—— 2026-12-06 已写进 ARCHITECTURE.md §4 与 ARCHITECTURE.en.md §4：根 `frontend/` = TS/Ink 前端**源码 + 构建**（`src/` → `dist/cli.js` 开发/测试用；`build:release` → `dist/xenon-ui.js`）；`xenon/frontend/` = Python 协议宿主（`host.py` ProtocolHost + `queries.py` + `assets/`），其中 `assets/xenon-ui.js` 经 `scripts/build_frontend_assets.py` 打包进 wheel

## 六、验收（1.2 结束时的自检）

- [x] 干净机器上，从 `pip install` 到一次真实交付，**< 5 分钟**，有 transcript —— 实测 37 秒（确定性 plan）/ 76 秒（真模型），见 `docs/evidence/install/`；
- [x] 一条 `xenon replay --why` 能在 2 分钟内讲清「为什么没交付」，不需要翻 jsonl；
- [x] 仓库里没有第二份「敏感路径 / 事件过滤 / 失败建议」的实现 —— 2026-12-06 核实：敏感路径单一来源 `utils/sensitive.py::classify_path`（#449；`frontend/queries._is_sensitive_path` 只是包装调用；`tool_node` 写黑名单为安全边界刻意保留自身匹配，docstring 已声明「不可用 classify_path 放行写」）；事件过滤单一来源 `frontend/queries.py::_event_signal`（#441）；失败建议单一来源 `kernel/failure_advice.py`（`loop_advice.py` 是卡死信号、不同概念）；脱敏单一来源 `utils/redact.py`（`mcp.registry._redact_text`/`report.redact`/`session.tool_results._redacted_params` 均包装或消费它）
- [x] 表面数量：命令组、模型可见工具、docs 入口，**没有增加**（或增加的同时退役了另一个）—— 2026-12-06 核实：P0 删死代码（`engine/result.py`、`mcp.registry` 的 `CATEGORY_KEYWORDS`/`tool_categories`）表面**下降**；P1 新增 3 个 component-matrix 场景落在既有 `docs/evidence/` 内；P3 新增 `docs/teaching/` 挂在「看懂内核」行内链接 + 「另有」目录，未新增第 7 个入口概念（docs 入口仍 6 个）；命令组 / `BUILTIN_TOOL_REGISTRY` 未增
- [x] 上面第五节全勾完 —— 2026-12-06：第五节 #4（frontend 关系）已勾，至此第五节全绿

只有这五条全部成立，才允许开始 #425 的评测重跑。
