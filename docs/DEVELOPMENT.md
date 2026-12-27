# Development Guide (开发者指南)

This document provides a comprehensive guide for developers contributing to Xenon, including environment setup, running tests across various scopes, platform nuances, the brand asset pipeline, and the evaluation harness.

---

## 1. Environment Setup (环境准备)

Xenon requires Python 3.10 or newer; CI runs the test matrix on 3.10, 3.11 and 3.12 (3.12 is the primary development version).

### Python Development Environment
```bash
# Clone and enter the repository
git clone https://github.com/xianyu-sheng/Xenon.git
cd Xenon

# Create and activate a virtual environment
python -m venv .venv
source .venv/bin/activate  # On Windows: .venv\Scripts\activate

# Install Xenon in editable mode with development dependencies
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
```

### Static Checks
Verify that the installed code compiles and passes linter checks:
```bash
python -m compileall -q xenon tests
ruff check xenon tests evals
```

---

## 2. Test Execution Recipes (测试执行指南)

Xenon's test suite uses pytest markers to differentiate between fast unit tests, end-to-end flows, and network-dependent live tests.

### A. Full Offline Test Suite (推荐日常运行)
Runs all unit and integration tests that do not require external network connections or live LLM credentials:
```bash
python -m pytest tests \
  -m "not live and not e2e" \
  -q --tb=short \
  --cov=xenon \
  --cov-fail-under=70 \
  --timeout=120
```

> **Clean offline run** (no keys, no network): set the provider keys empty and
> run the line above. `live` tests auto-skip unless `--run-live` is passed, and
> git-dependent tests skip with a reason when `git` is absent from `PATH`.
> CI gates **Python 3.10–3.12**; 3.13+ is not covered by the matrix, so a
> failure that only appears on 3.13 should first be confirmed against 3.12.


### A2. Kernel Contract Checks (单循环内核)
The kernel (`xenon/kernel/`) is a semantic layer: it must not import the legacy
engine, branch on concrete tool names, or perform direct side effects.  These
checks are fast and should run before touching kernel code:
```bash
python scripts/check_kernel_purity.py
python -m pytest tests/kernel -q
python -m pytest -m kernel_contract --collect-only -q
```
`kernel_contract` tests are the north-star contract: arbitrary tool names, a
lying model that must not deliver, and deterministic replay.  They xfail until
the runtime lands in #196.

### B. Deterministic CLI End-to-End Suite
Runs deterministic subprocess CLI integration tests:
```bash
python -m pytest tests/e2e -m e2e -q --tb=short --timeout=60
```

### C. Targeted Single Test or Module
To test a single module or test case during development:
```bash
# Run a specific test file
python -m pytest tests/test_public_api.py -v

# Run a specific test function by name
python -m pytest tests/test_b1_command_quoted.py -k "test_quoted" -v
```

### D. Live Tests (`-m live`)
Live tests communicate with actual LLM providers and external network services.
> **Note:** Live tests are excluded from default CI runs. They require valid API keys (e.g., `OPENAI_API_KEY`, `DEEPSEEK_API_KEY`). Avoid running concurrent live tests to prevent rate limit throttling.
```bash
# Run only if valid credentials are set in environment
export OPENAI_API_KEY="your-key"
python -m pytest tests -m "live" --timeout=180
```

---

## 3. Platform Differences & Known Baselines (跨平台差异)

CI validates on Ubuntu, Windows, and macOS. When developing locally, keep in mind these platform-specific considerations:

- **Windows:**
  - **Symbolic Links:** Symlink tests require Windows Developer Mode enabled or elevated administrative permissions (`SeCreateSymbolicLinkPrivilege`).
  - **Terminal / PTY:** Pseudo-terminal emulation on Windows uses conpty/winpty instead of Unix `pty`. Tests exercising raw Unix PTY flags are skipped or adjusted on Windows.
  - **Character Encoding:** Windows consoles may default to legacy code pages (e.g., CP936/GBK, CP1252). Xenon explicitly handles UTF-8 I/O normalization, but localized console output should be checked for encoding drift.
- **macOS:**
  - Standard BSD utility flags may differ slightly from GNU coreutils on Linux.
  - System temp directories reside under `/var/folders/...` rather than `/tmp`.
- **Linux:**
  - Reference environment matching GitHub Actions `ubuntu-latest`.

### 平台测试信号（哪个绿灯说明什么）

| 什么时候跑 | 范围 | 说明 |
|---|---|---|
| 每个 PR | `platform-smoke`（三平台，12 个文件） | 按**轴**挑的：路径/符号链接、子进程引号、编码、原子写、适配器、后端探测。本地实测 Windows：145 passed / 3 skipped（符号链接缺权限，带原因）/ 22s |
| 每周一 04:00 + 手动 | `platform-full`（Windows + macOS，全量离线套件） | 唯一的「Windows 真绿」证据。跳过必须能力探测并给原因（`-rs` 打印出来） |
| 每个 PR | `test`（Linux，全量 × 3 个 Python） | 参考平台 |

`platform-full` 只排除 `test_cached_startup_is_fast`：它测的是共享 CI 机器上的冷启动计时，是噪声不是平台属性。其余全部要跑。

> 历史 tracking issue：[#119](https://github.com/xianyu-sheng/Xenon/issues/119)（老的本机基线是「Python 3.14 + 非管理员：52 failed」，在 3.12 上复现不出来——本机全量 4551 passed）。

---

## 4. Brand Asset Pipeline (品牌资产生成管线)

The visual assets (animated GIFs, SVGs, and PNG logos) are deterministically rendered by a TypeScript canvas script located in `scripts/brand`.

### Building / Re-rendering Brand Assets
When modifying the logo geometry, startup animation frame data, or color palette:
```bash
cd scripts/brand
npm install
npm run render
```

### Output Artifacts
The render pipeline writes:
- `xenon/utils/_brand_frames.py` — terminal animation frame table (played by `xenon/utils/logo.py`).
- `docs/logo.svg` — Scalable vector logo.
- `docs/logo.png` — High-resolution static image.
- `docs/logo-animated.gif` — Animated runner sequence (embedded in the README).
- `docs/hero-terminal.svg` / `docs/hero-terminal.en.svg` — README hero terminals (zh/en).

`docs/demo.gif` is a hand-recorded terminal demo and is **not** produced by this pipeline.

> **Rule:** Only re-render and commit brand assets when changing the animation storyboard or source branding logic in `scripts/brand/src/`.

---

## 5. Evaluation Harness (`evals/`)

The `evals/` directory contains benchmarking and task evaluation suites for evaluating Xenon's agent reasoning and tool usage.

- **Offline mock evaluations** — deterministic fixtures, no API cost:

  ```bash
  python evals/runner.py --mode mock
  ```

  The report is written to `evals/reports/mock_report.md`. Real-model runs (`--mode real`) need provider credentials and are not part of CI.
- **Benchmark Catalogs:**
  See `docs/eval/XENON_BENCHMARK_CATALOG.md` and `docs/eval/XENON_EVAL_PROTOCOL.md` for methodology and protocol definitions.

---

## 6. Contribution Workflow & Good First Issues (任务认领与提交)

1. **Find an Unassigned Issue:**
   Always check that an issue has no assignee before starting. Good starting points include:
   - **#127:** `quality: expand Ruff ruleset — phase 1 (isort)` (good first issue)
   - **#120:** `quality: introduce incremental static type checking (mypy)`
   - **#126:** `evals: deterministic offline replay subset in CI`
2. **Comment to Claim:**
   Leave a comment on the issue stating you are working on it so duplicate efforts are avoided.
3. **Mandatory CI Evidence:**
   In your Pull Request description, include the command output demonstrating that linting and offline tests pass, following the template in `.github/PULL_REQUEST_TEMPLATE.md`.

### Inspect pytest cases from a past run (next release)

The structured `run_tests` pytest runner records selected node IDs and
outcomes alongside the existing counts. Replay reads the ledger offline.
It does not import the tested project or rerun tests.

```bash
python -m xenon replay task.jsonl --test-cases
python -m xenon replay task.jsonl --test-cases --node-id 'tests/test_cart.py::test_shipping[199]'
python -m xenon replay task.jsonl --test-cases --receipt-id RECEIPT_ID
```

Use the first command to find a receipt ID. Combine both filters to inspect
one exact node in one attempt. Each JSON row identifies the task, ledger
sequence, call and receipt. A later pass does not replace an earlier failure.
The revision is the Git HEAD observed before execution, with `-dirty` for
local changes, or empty when unavailable. It cannot reconstruct uncommitted
files. Parameter IDs are stored as part of node IDs, so keep secrets out of
test names.

- `passed`, `failed`, `skipped`, `xfailed`, `xpassed` and `error` distinguish
  call results from setup and teardown errors. `not_run` means selected but
  never executed, for example after a fail-fast stop.
- With complete coverage, `not_recorded` means the exact node was absent.
  A missing node with partial or unavailable coverage returns `unknown`.
  Legacy summaries, shell commands and non-pytest runs cannot supply details.
  A missing receipt returns an empty array.
- Each receipt keeps up to 4,096 node IDs of up to 768 UTF-8 bytes each.
  Incomplete collection, duplicates and overflow mark coverage partial.
  A missing or unreadable report leaves the original counts intact.
  Multiple results for one ID within a single invocation share one entry.
  This diagnostic view does not change claim verification or infer a file
  pass from one node.

### Check one regression across two snapshots

Use `xenon.regression.Regression` with **trusted offline inputs** only.
Provide relative names mapped to bytes. Put every test, fixture, assertion
helper and relevant configuration in the shared materials. Only application
code belongs in the two implementation maps. Both workspaces start fresh,
so a newly written test need not exist in the old revision.

```python
from pathlib import Path
from xenon.ledger import Ledger
from xenon.regression import Regression

trial = Regression(
    Path("shipping-pair"), Ledger.open("shipping.jsonl", task_id="shipping"),
    {"test_fee.py": b"from shipping import fee\nfrom xenon_expect import check\ndef test_fee(): check(fee(199))\n",
     "pytest.ini": b"[pytest]\n"},
    {"shipping.py": b"def fee(n): return 0\n"},
    {"shipping.py": b"def fee(n): return 8 if n < 200 else 0\n"},
    node="test_fee.py::test_fee", requirement="Orders below 200 pay 8",
    original=0, expected=8,
)
trial.run("baseline")
trial.run("candidate")
print(trial.report()["verdict"])  # fixed_for_scenario
```

Call the supplied `check(actual)` exactly once during that test with an
integer, string, boolean or None. Use non-sensitive values. The ledger stores
the requirement, values, file hashes, runner fingerprint and receipt links.
Inspect `report()["runs"]` for both outcomes and `report()["audit"]` for event
sequence numbers. Use `python -m xenon replay shipping.jsonl --test-cases`
to revisit the underlying results.

Only the specified original mismatch followed by a pass at the same call
site supports this scenario. A different baseline result is `not_reproduced`.
An import error, skip, missing check or environment drift is `unverified`.
A second mismatch is `still_failing`. Route controlled fixture edits through
`trial.write("candidate", "pytest.ini", data)`. This records a denial by
default. Explicit `allowed=True` records the attempt and resulting hashes.
Even a denial or an edit followed by restoration requires human review.
Use a fresh directory and ledger for each retry.

These are separate working directories, not OS sandboxes. The fingerprint
covers the interpreter, installed distribution versions and selected settings.
The runner cannot detect arbitrary external writes reverted between snapshots,
prove that all external inputs were declared or validate a human requirement.
Keep the trial isolated from other writers. No transcript commands are run.
