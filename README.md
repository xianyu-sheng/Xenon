# Xenon

[![CI](https://github.com/xianyu-sheng/Xenon/actions/workflows/ci.yml/badge.svg)](https://github.com/xianyu-sheng/Xenon/actions/workflows/ci.yml)
[![codecov](https://codecov.io/gh/xianyu-sheng/Xenon/branch/main/graph/badge.svg)](https://codecov.io/gh/xianyu-sheng/Xenon)
[![Release](https://img.shields.io/github/v/release/xianyu-sheng/Xenon)](https://github.com/xianyu-sheng/Xenon/releases)
[![GitHub stars](https://img.shields.io/github/stars/xianyu-sheng/Xenon?logo=github)](https://github.com/xianyu-sheng/Xenon/stargazers)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)

<p align="center">
  <img src="docs/logo-animated.gif" alt="Xenon — a pixel runner sprints along the middle line and dissolves into the blocky XENON wordmark" width="440">
</p>

<h3 align="center">Your agent says it's done. Xenon checks.</h3>

**Xenon is an independent verification layer for AI coding agents.** It compares claimed changes with Git and flags what still needs review. Use **Audit** after a session or **MCP** before an agent answers.
Works with Claude Code, Codex, DeepSeek Harness, Pi, OpenHands and SWE-agent.

**Try an offline audit** with Python 3.10+ and Git. No API key or session log required.

```bash
python -m pip install --upgrade xenon-harness==1.2.1
xenon demo
```

The synthetic log claims three edits. The temporary repository shows changes to `calc.py` and `test_calc.py`, but none to `CHANGELOG.md`.
The log mentions `pytest -q` without independent evidence that it ran. Use `xenon demo --json` for the structured report.

**Scope** · Audit and default MCP verification check changed paths. Optional checkpoints can track [literal text](docs/evidence/codex-checkpoints/) or [Python symbols](docs/evidence/pi-checkpoints/). These checks run without a model call and do not establish behavior.

**Did the fix work?** In a [reproducible shipping example](docs/evidence/regression-replay/README.md), both candidates pass their own tests. The original assertion expects a fee of 8. The implementation fix returns 8. The weaker test accepts 0. Run the example with `--compare` to check that one case independently.

The demo above uses the published 1.2.1 release. To reproduce the shipping example with the latest fixes, use a fresh virtual environment at the root of a `main` checkout.

```bash
python -m pip install -e ".[dev]"
python -X utf8 -I docs/evidence/regression-replay/run.py --compare
```

**Try Xenon Review on GitHub.** In a PR to this repository, list the paths you expect to change in the description’s `xenon-paths` block, one per line. For pushes to `main`, Review reads each first-parent commit message. With no declaration, a [green job can mean inventory only](https://github.com/xianyu-sheng/Xenon/actions/runs/51966293074/job/160670686560). Check the summary for the verdict.

[Real review · 6 paths matched](https://github.com/xianyu-sheng/Xenon/actions/runs/50469876464) · [Example and local check](docs/evidence/pr-audit/) · [Report a mismatch](https://github.com/xianyu-sheng/Xenon/issues/540)

**Follow five edits.** Keep `add` and implement `multiply` and `double`. What disappeared in edit 3, and was it restored by delivery? Xenon shows reported roles alongside observed text changes.

![Codex calls Xenon to track text that predates, survives or disappears during five edits](docs/evidence/codex-checkpoints/demo.gif)

**[What’s new in v1.2.1](https://github.com/xianyu-sheng/Xenon/releases/tag/v1.2.1)** · A one-time welcome, answer-first terminal and dashboard views, safer ledger continuation, and path checks that preserve case, leading dots and directories.

> **Research beta · v1.2.1** · The [nine offline cases](docs/evidence/false-completion/) use simulated receipts. The current kernel has not been re-benchmarked on SWE-bench. Do not use in production.

<p align="center">
  <a href="#audit-the-other-agents">Audit</a> ·
  <a href="#as-an-mcp-server">MCP server</a> ·
  <a href="#safety-approach">Safety</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#kernel-architecture">Architecture</a> ·
  <a href="#evidence-and-failure-semantics">Evidence</a> ·
  <a href="#benchmark">Benchmark</a> ·
  <a href="docs/README.md">Docs</a> ·
  <a href="#community-resources">Community resources</a> ·
  <a href="docs/ROADMAP_1.2.md">Roadmap 1.2</a> ·
  <a href="https://github.com/xianyu-sheng/Xenon/issues">Issues</a> ·
  <a href="README.zh-CN.md">简体中文</a>
</p>

> [!TIP]
> **The model proposes; the harness proves.** Xenon does not use an LLM judge or seven isomorphic engines. It keeps one `LoopRuntime`: the model emits capability actions, the catalog binds tools, the gateway returns receipts, the controller decides repair/debt, and the finalizer owns delivery commits.

## Audit the other agents

The same split works on someone else's session. Point Xenon at a Claude Code,
Codex, DeepSeek Harness, Pi, OpenHands or SWE-agent log and it separates
**what the log claims** from **what the worktree shows**:

```
$ xenon audit-external ~/.dsh/sessions/<ws>/<id>/session.v4.jsonl.zstd --workspace ~/repo
**❌ 声明与工作区冲突**
**日志声明：** 改动 3 个文件 · 命令 1 条；声明只是声明，不是证据。
**工作区实测：** 相对基线变动 2 个文件
## 与工作区冲突（1）
- `CHANGELOG.md` — 日志声称改过，工作区没有对应改动
```

A new agent is an adapter in `xenon/adapters/` — one record reader plus a
tool-semantics table — not a new pipeline. Six ship today (Claude Code, Codex,
DeepSeek Harness, Pi, OpenHands, SWE-agent) and the contract is pinned by a test
that runs every adapter. Where this is heading, and what it deliberately does
not do, is in [DIRECTION](docs/DIRECTION.md).

A real OpenHands session is audited end to end — with a one-command reproduction —
in [docs/evidence/openhands-audit](docs/evidence/openhands-audit/): the raw
trajectory, the model's patch, and a script that re-runs the audit and asserts the
verdict. No model, no key — anyone gets the same answer.

## As an MCP server

[Track two Pi agents editing one Python function](docs/evidence/pi-checkpoints/). The optional [Pi extension](integrations/pi/xenon-checkpoints/) samples before and after tool calls. Start MCP with `--ledger-dir` to resume or replay by ID.
Run `xenon replay docs/evidence/pi-checkpoints/session.jsonl` from the repository to trace the addition, deletion and restoration. [Experimental Codex and Claude Code hooks](integrations/hooks/)

Xenon exposes one way to run a task and four ways to answer "does that claim count?" for other agents:

```bash
xenon mcp-serve --workspace /path/to/repo --permission read-only
```

```bash
# register it in Claude Code (local config)
claude mcp add xenon -- xenon mcp-serve --workspace /path/to/repo --permission read-only
```

**DeepSeek Harness**: install it as a plugin from the market — enable **Custom plugin
indexes**, then **Discover → Add index source** →
`https://raw.githubusercontent.com/xianyu-sheng/Xenon/main/integrations/dsh-market/index.json`,
search `xenon`, **Install**. Details (and the manual one-line alternative) in
[AGENT_HARNESSES](docs/reference/AGENT_HARNESSES.md).

| Tool | What it does |
|---|---|
| `xenon_run_task` | runs one kernel turn in the workspace; returns the ledger pointer and evidence |
| `xenon_verify` | did these file changes actually happen? per claim `matched` / `contradicted` / `out_of_scope`, plus changes nobody claimed |
| `xenon_evidence` | reads a ledger: phase, evidence, claims ↔ receipts, calls actually made |
| `xenon_blocking_reason` | why this turn did not deliver, and what to do next (at most five decisive facts) |
| `xenon_audit` | audits another agent's transcript; separates contradictions from unverifiable claims |

Read-only and **fail-closed** by default: without an interactive approval channel, a call that
needs approval fails with a reason instead of hanging. The full install / register / permission /
troubleshooting manual is [MCP_SERVER](docs/reference/MCP_SERVER.md); the real Claude Code handshake is
recorded in [docs/evidence/mcp-claude-integration](docs/evidence/mcp-claude-integration/).

## Safety approach

Xenon separates *proposing* from *deciding*: the model may propose any action, a
deterministic policy decides whether it runs, and a separate finalizer decides
whether it becomes a permanent delivery. Two questions govern every action.

### Preventing unauthorized actions

- **The model proposes; the harness disposes.** `Strategy.propose` emits
  capability actions, but only `Policy.check` (deterministic veto / approval, no
  LLM in the loop) may pass them to the `ToolGateway` — the sole entrance for
  side effects.
- **Structural safety rules are never negotiated.** Writes outside the
  workspace, writes in read-only mode, and capability/effect mismatches are
  refused *without* asking — no grant overrides them.
- **`git push` and destructive commands need a human decision.** They are
  never silently allowed: each requires explicit approval, and is denied
  fail-closed when no approval channel exists (e.g. the MCP server).
- **Everything else beyond the default policy needs approval**, and a grant is
  **one-shot** by default — revoked after a single call, scoped to that exact call, with no persistent "allow everything".
- **The user's scope is a contract, not a hint.** "Don't modify X" travels from
  the turn text to the write scope to the tool boundary: a scoped negation can't
  silently widen into a global ban, and a denied path can't be written by
  accident. See the write-scope contract in [CLAUDE.md](CLAUDE.md).
- **Credentials are encrypted at rest** (Windows DPAPI; keyring optional), and
  MCP servers run **fail-closed**: without an interactive approval channel, a
  call that needs approval fails with a reason instead of hanging.

### Preventing irreversible actions

- **Only the `Finalizer` commits.** A failed preflight audit rolls the commit
  back instead of returning a paragraph that claims success.
- **Side-effecting calls are never replayed.** Crash recovery is per call: a
  `tool_started` without a receipt becomes "outcome unknown" plus debt, so a
  restart cannot silently repeat a destructive action.
- **Unverifiable work blocks delivery.** Claims must bind to ledger receipts
  (V0 exit code / no-op write / commit sha → V1 step closure → V2 global
  obligation coverage); a semantic requirement that cannot be checked
  deterministically is `abstained`, never dressed up as a pass.
- **Debt and abstention are explicit.** Gaps become debt that blocks delivery
  until a fact exists or the user explicitly accepts it; the hash chain proves
  the process was not tampered with.

These mechanisms are exercised end-to-end in
[`docs/evidence/component-matrix`](docs/evidence/component-matrix/) (nine
real-task scenarios, **54/54** assertions) and audited in
[`docs/reference/EXTERNAL_AUDIT.md`](docs/reference/EXTERNAL_AUDIT.md).

## How is this different from Claude Code

Capability-wise the two are close: a terminal agent, multi-turn, tool calls, MCP, plan mode, approvals. If you want a **polished coding agent today**, use Claude Code.

Xenon targets a different question — **what entitles it to say "done"**:

- **Delivery has a physical boundary.** Only the `Finalizer` commits; if the preflight audit fails, that commit is rolled back instead of returning a paragraph claiming success.
- **Claims must bind to facts.** If the model says "created 3 files", those paths must appear in ledger receipts, or the gap becomes debt that blocks delivery.
- **Unverifiable stays abstained.** Semantic requirements that cannot be checked deterministically are reported as unverified, never dressed up as a pass.
- **Every step replays.** One append-only ledger means `/evidence` shows the same truth the harness acted on, not the model's self-report.
- **Hard rules are never negotiated.** Writes outside the workspace, writes in read-only mode, and capability/effect mismatches are refused *without* asking; `git push` and destructive commands require an explicit human approval (denied fail-closed when nobody can answer); anything else beyond the current policy goes through a one-shot grant that is revoked after a single call.

One line: **Claude Code makes you faster; Xenon tries to make "done" checkable.**

## Kernel architecture

```text
TaskSpec
  → LoopRuntime (single writer, explicit phase machine)
      view      = Projection(ledger[0..seq], catalog, spec)
      action    = Strategy.propose(view)        # model proposal only
      decision  = Policy.check(view, action)    # deterministic veto / approval
      receipt   = Gateway.execute(action)       # only side-effect entrance
      verdict   = Controller.reconcile(...)     # V0 / V1 / V2
      event     = Runtime.append(...)           # only durable write
  → Finalizer (stage verified paths, create delivery commit)
```

### Seven invariants

- **I1 single writer**: only `LoopRuntime` appends ledger events.
- **I2 single entrance**: tool effects go through `ToolGateway`; delivery commits belong to `Finalizer`.
- **I3 single source of truth**: the ledger is the only truth; everything else is a read-only projection with `input_seq`.
- **I4 semantic interface**: the kernel sees capabilities / obligations / receipts; tool names live only in the catalog.
- **I5 proposal/fact separation**: model output is `claim-*` / `hyp-*`; only the binder produces `fact-*`.
- **I6 single decision right**: `VerificationController` decides repair / replan / abstain / abort.
- **I7 replayable**: the same ledger prefix yields byte-identical projections, with zero network during replay.

## Evidence and failure semantics

| Tier | Check | Authority |
|---|---|---|
| **V0** | exit code, no-op write, target match, real test target, commit sha, worktree delta | controller |
| **V1** | whether a step's `expects` were closed by a fact | controller |
| **V2** | global obligation coverage, negative facts, semantic gap | deterministic binder + user abstention |

- A tool failure is never guessed into a success by keywords;
- zero matches is `unresolved`, multiple matches is `ambiguous` — neither silently picks one;
- semantic requirements that cannot be verified deterministically are `abstained`, not passed;
- debt blocks delivery until a fact exists or the user explicitly accepts it;
- the hash chain proves the process was not tampered with; it does not prove the conclusion.

## Quick start

Requires **Python 3.10–3.12** and **Node.js 20+** (the interactive UI is a TypeScript front-end; the wheel ships it prebuilt).

```bash
pip install xenon-harness
xenon --version   # 1.2.1
xenon             # first run: the UI tells you to type /setup if no key is configured
```

> PyPI mirrors (Tsinghua, Aliyun, …) can lag the new release; if pip reports `No matching distribution found`, install the wheel straight from GitHub Releases (mirror-independent):
>
> ```bash
> pip install https://github.com/xianyu-sheng/Xenon/releases/download/v1.2.1/xenon_harness-1.2.1-py3-none-any.whl
> ```

Windows: add pip's Scripts directory to `PATH`, or use `python -m xenon`.

```bash
# from source
git clone --depth 1 https://github.com/xianyu-sheng/Xenon.git
cd Xenon && python -m venv .venv
.venv/Scripts/python -m pip install -e .        # Windows
source .venv/bin/activate && pip install -e .   # Linux / macOS

# build the interactive front-end (a checkout has no bundle; a wheel does)
cd frontend && npm ci && npm run build:release && cd ..
```

### Read a public page in the interactive session

Try `Read https://example.com` or `Summarize https://example.com`. Check the destination in the approval prompt. A direct read uses one anonymous GET and displays a text excerpt with its source. A summary sends that excerpt to your configured model without tools. A successful fetch records what the site returned. It does not establish that the page or summary is accurate.

Use one public HTTPS link, without credentials or signed parameters. URLs and excerpts enter the local ledger. This shortcut accepts uncompressed UTF-8 HTML, plain text, Markdown, CSV and JSON up to 512 KiB, shows up to 3,800 characters and does not follow redirects. It cannot render JavaScript. An explicit HTTPS proxy handles its own DNS and destination filtering.

For a current weather check, try `今天重庆天气怎么样`. For a single city in Xenon’s Chinese city list, the interactive client shows the wttr.in URL for approval and uses the same HTTPS reader. It checks the returned location and local forecast date. No shell or model is needed for this shortcut. Requests for other dates, multiple cities, or an explicitly named MCP tool stay in the normal task loop.

## Benchmark

In read-only mode, try `Read build.cfg and return only the value of build_no.` on a flat file containing `build_no=001`. Xenon can verify the literal value against a full read with no model call.

Try [three read-only workspace tasks](docs/evidence/basic-tasks/README.md) with scripted responses or a local model. The checks score answers and source receipts separately from the historical SWE-bench results below.

| Item | Value |
|---|---|
| Protocol | fully blind: no official test patch during solving, no FAIL_TO_PASS names in the prompt |
| Loop | a single `LoopRuntime`; modes are its phase configuration |
| Model | `deepseek-v4-flash`, official API |
| Verdict | official `swebench` harness; FAIL_TO_PASS all pass, PASS_TO_PASS no regressions |
| Repetition | 3 independent runs, averaged; every run published |
| Recorded | 2026-10-16 (v0.9.4 stage) |

| Sample | This framework | Previous v0.8.5 |
|---|---:|---:|
| Frozen 30 (seed 20260729) | **62.2%** | 63.3% |
| Zero-overlap held-out (seed 20261016) | **52.2%** | 46.7% |

> **Scope**: these numbers measure the 2026-10-16 framework, **not the 1.0 single-loop kernel**.
> The kernel has not been re-run under the same protocol; read them as the previous generation's
> level. The re-run is on the roadmap (see Issues), and the result will be published either way.

## What 1.0 means

1.0 is not a feature drop; it settles what entitles the harness to say "done":

- **Every turn is on the ledger** — including plain conversation. `/evidence` shows the same truth the harness acted on.
- **One execution and verification chain**: the seven isomorphic engines are gone; a mode is just a phase profile of the same loop.
- **Delivery has a physical boundary**: only the `Finalizer` commits; a failed preflight audit rolls that commit back.
- **Crash recovery is per call**: a `tool_started` without a receipt becomes "outcome unknown" plus debt — side-effecting calls are never replayed automatically.
- **Credentials are encrypted at rest**: Windows DPAPI (keyring optional); plaintext only as a labeled fallback.
- **One UI**: a TypeScript (Ink) front-end shipped inside the wheel; the built-in editor is an explicit opt-in, never a silent fallback.
- **Bidirectional MCP**: Xenon consumes other MCP servers and **runs as one** for Claude Code and friends.

## What 1.1 adds

These screenshots document a real v1.1 session. The layout and controls have since changed on `main`.

<p align="center">
  <img src="docs/evidence/component-matrix/img/dashboard-grid.png" alt="Xenon dashboard after two real turns: the read-only answer is marked partial, the diff shows the verified calc.py patch, the execution panel shows the hash chain, and the evidence chain is complete" width="900">
</p>

The screenshot above is not a mockup. It is `docs/evidence/component-matrix/capture_dashboard.py` starting the shipped front-end (`node frontend/dist/cli.js`) under a real ConPTY, typing two turns, answering the approval card, and pointing headless Chrome at the live page:

| Turn | Input | What the panels show |
|---|---|---|
| 1 | `读 README.md 和 calc.py，告诉我 add 函数有什么 bug，先不要改任何文件。` | 4 `read` receipts, answer quoted from the files, **evidence `partial`** — it says it did not run pytest, and the chip agrees |
| 2 | `修复 calc.py 里的 add … 然后运行 python -m pytest tests -q 确认通过。` | `apply_patch` + approval + `test_run`, **evidence `verified`**, Diff `M calc.py`, delivery commit `ff28727` |

- **Local dashboard** — `xenon --dashboard` (or `/dashboard`) serves the panels on `127.0.0.1` with a random port and a per-process token (`401` without it, `XENON_DASHBOARD=0` disables it). Four-panel grid at ≥1400px, tab layout below; terminal and browser drive the **same** kernel session and the same approval.
- **TypeScript + Ink front-end** shipped prebuilt inside the wheel: runner animation, welcome card, status bar, approval / plan / question panels.
- **Write-scope contract reaches verification** — "先不要改任何文件" no longer opens `file_changed` debt for a file the user asked you not to touch; a relative "不要修改其他文件" keeps the named target writable.
- **A read of named files is a floor** — "读 README.md 和 calc.py" can no longer be reclassified as chat and answered from memory; the turn runs as a read-only tool turn.
- **Component matrix**: nine real-task scenarios through the shipped entry point, **54/54** assertions, wall clock and billed tokens recorded in [`docs/evidence/component-matrix`](docs/evidence/component-matrix/).

<p align="center">
  <img src="docs/evidence/component-matrix/img/dashboard-tabs.png" alt="The same session in tab layout below 1400px: overview with per-model tokens, cost and cache-hit rate" width="900">
</p>

## Documentation

- [Direction (定位与不做清单)](docs/DIRECTION.md) · [Roadmap 1.2](docs/ROADMAP_1.2.md)
- [Operation guide (English quick start)](docs/GUIDE.md) · [完整手册](docs/OPERATION_GUIDE.md)
- [Architecture](docs/ARCHITECTURE.en.md) · [ADR 0001](docs/adr/0001-single-loop-kernel.md)
- [Harness](docs/reference/HARNESS.md) · [MCP server](docs/reference/MCP_SERVER.md) · [External audit](docs/reference/EXTERNAL_AUDIT.md)
- [Irreversible actions — veto, approvals, finalizer](docs/reference/IRREVERSIBLE_ACTIONS.md) · [Threat model](docs/THREAT_MODEL.md)
- [Component matrix (real tasks, per-scenario ledgers)](docs/evidence/component-matrix/) · [Dashboard design](docs/design/dashboard.md)
- [Extending](docs/EXTENDING.en.md)
- [Evaluation](docs/eval/XENON_EVAL_PROTOCOL.md) · [Results](docs/notes/EVAL_RESULTS.md)
- [Contributing](CONTRIBUTING.md) — where a change belongs, the three seams, claimable tasks
- [Articles (engineering notes)](docs/articles/) · [Reproduce the OpenHands audit](docs/evidence/openhands-audit/)
- [Changelog](CHANGELOG.md)

## Community resources

[Xenon: Making an Agent’s “Done” Checkable](https://code.koa.coach/xenon) is an illustrated, AI-written guide by [SaumilBapat](https://github.com/SaumilBapat) on Koa Code. New maintainers can follow the source links from [how the ledger records a run](https://code.koa.coach/xenon#chapter-ledger-is-the-record) to [how Xenon audits another agent](https://code.koa.coach/xenon#chapter-auditing-another-agent).

The guide is independently maintained. The [edition shared in Discussion #523](https://github.com/xianyu-sheng/Xenon/discussions/523) references [`557e1d4`](https://github.com/xianyu-sheng/Xenon/commit/557e1d4275fbb324cb494ec268ac230e39d71bca) and may differ from `main`.

## Honest boundaries

- **This is a research beta.** Mechanisms are in place with real TTY and real-task evidence, but coverage is narrow; the kernel path has not been re-benchmarked, and there is no multi-user or long-horizon validation. Use mature tools in production.
- The hash chain proves process integrity, not conclusion truth.
- Abstention is a product behavior, not a hidden failure.
- **Approval is a human decision on a single call — not a sandbox, and not proof of safety.** Approving `run X` means "I accept this call", not "the content that led to it was trustworthy". Use OS- or container-level isolation for untrusted code and run external MCP servers in a controlled environment. See [Irreversible actions](docs/reference/IRREVERSIBLE_ACTIONS.md).
- SWE-bench numbers are limited by sample and budget; read them with EVAL_RESULTS.

## License

MIT
