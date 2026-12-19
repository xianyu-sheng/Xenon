# 贡献指南

感谢你关注 Xenon。Xenon 是一个面向终端和编程任务的开源 AI Agent 工作区，欢迎提交问题、文档改进和代码贡献。

## 先弄清改动该落在哪（贡献者地图）

一句话：**Xenon 是 agent 的验证层**——模型可以提案，只有证据能结案，包括别的 agent 说自己「做完了」。
一条控制流：`TaskSpec → LoopRuntime → Strategy.propose → Policy.check → Gateway.execute →
Controller.reconcile → Ledger.append → Finalizer`。判定只有一处，账本是唯一真相。

这次大迁移的来龙去脉：[#192](https://github.com/xianyu-sheng/Xenon/issues/192)（单循环内核 EPIC）·
[#202](https://github.com/xianyu-sheng/Xenon/issues/202)（拆掉 7 个 engine）·
[#200](https://github.com/xianyu-sheng/Xenon/issues/200) ·
[#203](https://github.com/xianyu-sheng/Xenon/issues/203)。

> **先看目录名**：`xenon/engine/` 是**历史名字**，今天仍在承载工具执行层（`xenon/catalog/gateway.py`
> 就在 import 它），不是待删的旧代码；`xenon/nodes/`、`xenon/repl/` 同样活着。
> `scripts/check_kernel_purity.py` 只禁止 `xenon/kernel/` 反向 import 这三个包
> （语义层不该认识具体工具和界面），不代表它们已经冻结。

### 我要改的东西，落在哪

| 我要改的是 | 落在 | 由什么守住 |
| --- | --- | --- |
| 模型能调用什么工具、什么参数 | `xenon/catalog/`（ToolSpec）→ `xenon/nodes/`（执行） | `scripts/check_kernel_purity.py` · [THREAT_MODEL](docs/THREAT_MODEL.md) |
| 什么时候允许、什么时候拒 | `xenon/kernel/policies/` | 权限只有一处实现 |
| 循环怎么推进（阶段 / 预算 / 止损） | `xenon/kernel/runtime.py` · `xenon/kernel/phases.py` · `xenon/modes.py` | 模式元数据单一来源 |
| 什么才算「做完了」 | `xenon/kernel/controller.py` · `xenon/kernel/finalize.py` | `unverifiable` 永远不等于 `contradicted` |
| 一条事实怎么落盘 | `xenon/ledger/` | 追加写 · 单写者 · 可回放 |
| 用户看到什么 | `xenon/repl/` · `xenon/report.py` · `xenon/frontend/` | 视图只是投影：可以折叠，不能吞事实 |
| 「为什么没交付」 | `xenon/replay.py` | `xenon replay <ledger> --why` |
| 审计别的 agent / 对外工具面 | `xenon/adapters/`（各 agent 读取器）· `xenon/external.py`（判定）· `xenon/mcp/server.py` | 判定只有一份实现：`compare_claims()` |
| 无头入口 / 子代理 | `xenon/harness/` | 子代理默认只读 |

逐目录职责在 [ARCHITECTURE](docs/ARCHITECTURE.md) 第 4 节；这里只给判断依据，不抄那份清单。

### 新增能力 = 三个扩展点，不是第四个引擎

（别和 [DIRECTION](docs/DIRECTION.md) 里的「三个接缝」混了：那三个是**产品集成缝**
S1/S2/S3，这里说的是**代码往哪扩**。）

1. **新工具** = 一个 `ToolSpec` + capability（`read / search / discover / edit / verify / vcs / shell / remote`），
   不是新 engine。工具名只活在 catalog，内核按 capability 说话。
2. **新行为分支** = 一个 `Strategy`（提案）或 `Policy`（取舍），不是往 runtime 里塞 `if`。
3. **新证据** = 一条账本事件 + 一个只读投影，不是新状态文件。

**表面是棘轮**：加 MCP 工具、命令组或 `docs/` 顶层文档，必须在同一提交改
`scripts/check_direction.py` 的 `BUDGET`——让「加了什么」出现在 diff 里，并回答「退役了什么」。

### 本地自检（可直接复制）

```bash
python -m pytest tests -q -m "not live"
python -m ruff check xenon tests scripts
python -m mypy
python scripts/check_docs_refs.py      # 文档引用不能指向已删除的文件
python scripts/check_direction.py      # 表面预算 / 单一实现守卫
python scripts/check_broad_except.py   # 核心里的宽 except 必须写理由（#122）
python scripts/check_kernel_purity.py  # 内核不认识具体工具名
```

Windows 上 `tests/test_startup_performance.py::test_cached_startup_is_fast` 偶发超时（计时器分辨率），
可 `--deselect` 单列排除并在 PR 里注明。

### 测试与证据的要求

- 新测试**必须在没有你的改动时失败**，并在 PR 里写清你怎么验证的；
- 覆盖率门槛由 CI 固定，**不靠改数字过**：不降门槛、不加 `# pragma: no cover` 绕路；
- **mock 不是真实证据**：mock 证明接线，不证明行为；声称「真的跑过」的结论要附真实命令与输出；
- **LLM judge 不是判定**：判定要么是确定性代码，要么留给用户裁——不要让模型给自己的输出打分当结论。

### 三个现在就能认领的任务

| Issue | 要什么 | 第一步 |
| --- | --- | --- |
| [#461](https://github.com/xianyu-sheng/Xenon/issues/461) | `audit-external --redact`：报告要能公开发布 | 在 `external.py` 加纯函数 `redact_paths(result, *, home)`，只在渲染前变换一次 |
| [#462](https://github.com/xianyu-sheng/Xenon/issues/462) | 用会话日志里的 `cwd` 作默认工作区 | 给 adapter 加可选 `workspace_hint()`，没实现的返回 `None` |
| [#464](https://github.com/xianyu-sheng/Xenon/issues/464) | 第三方独立标注 10 条裁决样本（**不用写代码**，30–45 分钟） | 按 [VERDICT_PROTOCOL](docs/eval/VERDICT_PROTOCOL.md) 自己判，先别看答案 |

认领方式：在 issue 下回一句「认领」——GitHub 只允许把 issue 分配给在该 issue 评论过的人，
那一句是必需的，不是流程表演。完整清单见置顶的[贡献者入口 #144](https://github.com/xianyu-sheng/Xenon/issues/144)。
#463（失败调用不算声明）已有人在做。

## 反馈渠道

- GitHub Issues：缺陷、功能设计与跨平台讨论（中文 / English 均可）。
- GitHub Discussions：功能建议、体验反馈与路线图见置顶的[路线图与反馈收集](https://github.com/xianyu-sheng/Xenon/discussions/143)。
- 想认领任务？置顶的[贡献者入口 #144](https://github.com/xianyu-sheng/Xenon/issues/144) 列了新人友好任务与认领流程。
- GitHub Pull Requests：正式代码合并入口。
- 安全问题请勿开公开 issue，按 [SECURITY.md](SECURITY.md) 的流程私下报告。

## 提交 Issue

请尽量提供：

- Xenon 版本（例如 `xenon --version` 的输出）。
- Python 版本和操作系统。
- 使用的模型或 Provider（不要粘贴 API Key）。
- 最小复现步骤、实际结果和期望结果。
- 相关命令、错误信息和经过脱敏的日志。

## 提交 Pull Request

1. 从 GitHub 的 `main` 分支创建分支；**先看 issue 是否已被 assign**——已被认领的任务请勿重复开工。
2. 保持改动聚焦，并为行为变化补充测试或文档。
3. 本地验证（与 CI 的 lint / 测试范围一致，见 `.github/workflows/ci.yml`）：

   ```bash
   ruff check xenon tests evals
   python -m mypy
   pytest -q -m "not live"
   ```

   详细的本地测试命令、跨平台差异与构建管线见 [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md)。

4. **PR 描述必须包含「CI 证据」段落**（评审的必读项，模板见 `.github/PULL_REQUEST_TEMPLATE.md`）：

   [Xenon Review](docs/evidence/pr-audit/) 另行核对文件路径。请在模板的 `xenon-paths` 区块按预期范围列出仓库相对路径，重命名写新旧两条。留空只生成清单。路径匹配不能替代下面的 CI 证据。维护者直接提交到 `main` 时，每个提交正文都应附声明，推送前运行 `python docs/evidence/pr-audit/review.py --commit .`。

   - 附上你**实际执行的完整命令**与**完整结果行**，例如：
     - 针对性测试：`python -m pytest tests/test_xxx.py -q` → `N passed`
     - 全量离线测试：`python -m pytest tests -m "not live" -q` → 输出尾行
     - 静态检查：`python -m ruff check xenon tests` → `All checks passed!`
   - **新增/修改的测试必须在没有你的改动时失败**（证明它真的锁住了行为），并在 PR 里说明验证方式；
   - 与 `main` 分支同命令的结果对比：**不得出现新增失败**。Windows 本地的 symlink / PTY 等已知基线失败可以不计，但请在 PR 中注明；
   - 附上 CI 运行链接。fork 首次贡献者的 workflow 需要维护者点一次批准——批准后请确保跑绿；
   - 只写「本地跑过没问题」而不附命令与输出的 PR，评审会要求补齐证据后再审。

5. 不要提交凭证、个人配置、构建产物或供应商真实响应。
   **也不要把 dogfood 会话的产物提交进 `main`**：`e2e_scratch/`、`e2e_*.txt`、
   `xenon: …` 这类会话提交只会在仓库历史里留下噪声（2026-11-30 清理过 27 个）。
   跑自测请在临时目录或一次性分支里做；需要留证据的，走 `docs/evidence/` 并说明它证明了什么。
6. 文档中声明功能所属版本时，只写**已发布**的版本号：源码中的 `__version__` 始终等于最近一次发布的版本，不代表 `main` 上刚合并的功能已经发布。未发布的功能请写「下一版本」，不要写成当前版本号——这是曾经让两位贡献者白做工的坑。

### Python 类型检查

用 `python -m pip install -e ".[dev]"` 安装开发依赖后，在仓库根目录运行
`python -m mypy`。本地和 CI 的 `typecheck` job 都按 Python 3.10 检查
`pyproject.toml` 中 `[tool.mypy]` 的 `files` 白名单。

1. 扩展白名单时，先用 `python -m mypy path/to/module.py` 检查候选文件。
2. 根据报错位置和错误码修正类型注解或收窄类型。确需忽略时，使用
   `# type: ignore[错误码]` 并就地说明原因。mypy 会报告多余的忽略。
3. 将文件路径加入 `files`，再运行 `python -m mypy` 验证整个白名单。

如果类型检查发现运行时缺陷，请另提 PR 并附回归测试。

## 依赖升级策略 (Dependency Upgrade Policy)

Xenon 使用 Dependabot 每周自动检查依赖更新（涵盖 `pip` 运行时依赖、`scripts/brand` npm 依赖以及 GitHub Actions），并通过分组合并减少 PR 噪声。

### 合并前最小验证清单 (Pre-merge Checklist)
Dependabot PR 严禁绕过 CI。合并前必须由维护者完成以下最小验证：
1. **CI 必须全绿**：静态检查 (`ruff check`)、离线全量测试 (`pytest -m "not live"`) 必须全部跑绿通过；
2. **不锁死精确版本**：保持运行时依赖下界原则（如 `package>=x.y.z`），不引入锁定精确版本的约束；
3. **核心依赖回归验证**：若更新涉及核心库（如 `httpx`、`tiktoken`、`rich`、`jedi` 等），需在审查时确认无废弃 API 或破坏性行为变化；
4. **运行时代码纯净性**：不为单纯通过 Dependabot PR 而侵入性改动核心运行时代码。

---

# Contributing (English)

Thank you for your interest in Xenon, an open-source AI agent workspace for
terminal and programming tasks. Issues, documentation improvements and code
contributions are all welcome. The section above is the authoritative (Chinese)
version; this is a concise English mirror of the essentials.

## Where a change belongs (one paragraph)

`xenon/kernel/` decides and records; `xenon/catalog/` + `xenon/nodes/` speak concrete
capability; `xenon/repl/` and `xenon/harness/` are the two entrances (interactive and
headless); `xenon/ledger/` is the only truth. Directory names are historical: `engine/`,
`nodes/` and `repl/` are **live**, and `scripts/check_kernel_purity.py` only forbids the
kernel from importing them. New capability = a `ToolSpec`, a `Strategy` or a `Policy` —
never a new engine. The full map is the Chinese section above; per-directory duties are
in [ARCHITECTURE §4](docs/ARCHITECTURE.md).

## Feedback channels

- **GitHub Issues** — bugs, feature design, cross-platform discussion (Chinese
  or English).
- **GitHub Discussions** — feature ideas, feedback and the roadmap live in the
  pinned [Roadmap & Feedback](https://github.com/xianyu-sheng/Xenon/discussions/143) thread.
- **Looking for a task?** The pinned [contributor entry point #144](https://github.com/xianyu-sheng/Xenon/issues/144)
  lists starter tasks and how to claim one.
- **GitHub Pull Requests** — the merge path for code.
- Security issues must **not** be filed publicly; follow the private reporting
  process in [SECURITY.md](SECURITY.md).

## Filing issues

Please include: the Xenon version (`xenon --version`), Python version and OS,
the model/provider in use (never paste API keys), minimal reproduction steps,
expected vs. actual results, and sanitized logs or error messages.

## Submitting a pull request

1. Branch from `main` and **check the issue is not already assigned** — do not
   start work on a claimed task.
2. Keep the change focused; add tests or docs for behavior changes.
3. Verify locally (same scope as CI, see `.github/workflows/ci.yml`):

   ```bash
   ruff check xenon tests evals
   python -m mypy
   pytest -q -m "not live"
   ```

   For detailed local test recipes, cross-platform notes, and brand asset pipelines, see [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md).

4. **The PR description must include a "CI evidence" section** (required for
   review; template in `.github/PULL_REQUEST_TEMPLATE.md`):

   [Xenon Review](docs/evidence/pr-audit/) checks paths separately. List expected repository-relative paths in the template’s `xenon-paths` block, including both sides of a rename. A blank block produces an inventory only. Keep the CI evidence below even when paths match. Maintainers committing directly to `main` should declare paths in each commit body and run `python docs/evidence/pr-audit/review.py --commit .` before pushing.

   - The exact commands you ran and their full result lines (targeted tests,
     the offline suite, and ruff).
   - New or modified tests **must fail without your change** — state how you
     verified that.
   - A comparison against `main` with the same commands: **no new failures**.
     Known baseline failures on your platform (e.g. symlink/PTY tests on
     Windows) may be excluded if noted in the PR.
   - A link to the CI run. First-time fork contributors need a maintainer to
     approve the workflow run once — make sure it is green afterwards.
   - PRs that only say "works locally" without commands and output will be
     asked for evidence before review.
5. Never commit credentials, personal configuration, build artifacts, or real
  vendor responses. **Do not commit dogfood scratch to `main` either** —
  `e2e_scratch/`, `e2e_*.txt` and `xenon: …` session commits are noise in the
  history. Run self-tests in a temp directory or a throwaway branch; anything
  worth keeping goes under `docs/evidence/` with a note on what it proves.
6. When docs claim a feature belongs to a version, only cite **released**
   versions: `__version__` always equals the latest release and does not mean
   features merged into `main` have shipped. Write "next release" for
   unreleased features instead of a concrete version number.

### Python type checking

Install the dev dependencies with `python -m pip install -e ".[dev]"`, then run
`python -m mypy` from the repository root. This uses the same Python 3.10 target
and `files` allowlist in `[tool.mypy]` in `pyproject.toml` as the CI `typecheck` job.

1. To extend the allowlist, check the candidate with
   `python -m mypy path/to/module.py`.
2. Use each diagnostic's location and error code to fix annotations or narrow
   types. If an ignore is necessary, use `# type: ignore[code]` and explain the
   reason beside it. Mypy reports unused ignores.
3. Add the path to `files`, then rerun `python -m mypy` to check the entire allowlist.

If type checking uncovers a runtime bug, submit a separate PR with a regression test.

## Dependency Upgrade Policy

Xenon uses Dependabot to automatically check for dependency updates weekly across `pip` runtime dependencies, `scripts/brand` npm dependencies, and GitHub Actions workflows, grouping minor and patch updates to minimize PR noise.

### Pre-merge Checklist
Dependabot PRs must never bypass CI. Maintainers must verify the following before merging:
1. **All CI checks must pass**: Static analysis (`ruff check`) and offline tests (`pytest -m "not live"`) must be green.
2. **Preserve lower-bound policy**: Do not lock exact pinned versions; preserve lower-bound version specifications (e.g. `package>=x.y.z`).
3. **Core dependency regression review**: For critical dependencies (such as `httpx`, `tiktoken`, `rich`, `jedi`), verify there are no breaking changes or deprecated API usages.
4. **Runtime code purity**: Do not alter runtime behavior or hack core logic solely to satisfy an automated bump.

