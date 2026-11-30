# `xenon replay --why` on real ledgers (2026-11-30)

Environment: Windows 11 · Git-Bash · Python 3.12.4 · Xenon 本地构建（本轮改动）

两条账本都是**真实模型回合**留下的（不是构造的用例）：一条未交付、一条已交付。
命令是纯读账本的：不启动模型、不读工作区、不看时钟。

## 1. 未交付 —— D 盘枚举 .exe 的那一轮

账本：`~/.xenon/ledger/repl/repl-2e0eb8602d22.jsonl`（111 事件）

```
$ xenon replay ~/.xenon/ledger/repl/repl-2e0eb8602d22.jsonl --why
结论      未交付 · evidence=- · phase=blocked
原因      任务在最多3轮外循环后仍未完成，不自动交付：展示已验证成果与未完成债务，由用户决定接受半成品还是继续。
决定性事实 5 条（另有 11 条已省略，见 --timeline）
     19  tool_receipt     bash -> timeout: 命令执行超时 (60.0s): Get-ChildItem -Path 'D:\' -Recurse -File -Filter *.exe -ErrorAction SilentlyContinue | Select-Object -ExpandProperty FullName …
     33  tool_receipt     bash -> failed: SecurityError: 命令包含未授权的 shell 变量/替换（未加引号的 $变量、$()、反引号、进程替换），为防止运行时拼装命令已拦截。命令工具不接受未加引号的 $变量；需要 PowerShell 变量或多步逻辑时用 `run_script(language="powers…
     39  policy_decision  veto: stalled: 180s without new information [2 consecutive calls produced no new information (last progress: none)]（范围：stall）
     77  policy_decision  veto: stalled: 180s without new information（范围：stall）
    106  user_approval    审批未通过：用户拒绝
未兑现   receipt status: timeout, receipt status: failed
下一步   The call timed out.  Do not repeat it unchanged: narrow the target (one file, a smaller range) or use a cheaper check.
```

读法：先看到「未交付 + 为什么」，然后是**最有决定性的 5 条**（这一轮共 16 条候选，其余 11 条只出现在 `--timeline` 里）：
一个 60s 超时的目录扫描、一次被命令预检拦下的 `$变量` 拼装、两次 stall veto、最后一次用户拒绝。

## 2. 未交付 —— 等待审批时超时

账本：`~/.xenon/ledger/repl/repl-ffb7160d3b6c.jsonl`

```
$ xenon replay ~/.xenon/ledger/repl/repl-ffb7160d3b6c.jsonl --why
结论      未交付 · evidence=- · phase=tool_call
原因      verify requires approval（范围：verify, pytest test_calc.py）
决定性事实 2 条
     48  policy_decision  require_approval: verify requires approval（范围：verify, pytest test_calc.py）
     52  tool_receipt     test -> timeout: 测试执行超时 (60s): 'C:\Python314\python.exe' -m pytest
下一步   The call timed out.  Do not repeat it unchanged: narrow the target (one file, a smaller range) or use a cheaper check.
```

## 3. 已交付 —— 说清「凭什么算交付」

账本：`~/.xenon/ledger/desc-live.jsonl`

```
$ xenon replay ~/.xenon/ledger/desc-live.jsonl --why
结论      已交付 · evidence=verified · phase=finalized
决定性事实 无（没有失败回执、被拒策略或未兑现的债）
依据      1/1 条声明有回执 · 1 个文件被核实（a.py）
```

已交付的运行不输出「原因」（那只会打印阶段名），换成「依据」：几条声明有回执、几个文件被核实。

## 4. `--json`（机读同结构）

```
$ xenon replay ~/.xenon/ledger/repl/repl-ffb7160d3b6c.jsonl --why --json
{
  "events": 52,
  "delivered": false,
  "status": "not delivered",
  "evidence_status": "",
  "final_phase": "tool_call",
  "reason": "verify requires approval（范围：verify, pytest test_calc.py）",
  "open_debt": [],
  "facts": [
    {
      "seq": 48,
      "kind": "policy_decision",
      "text": "require_approval: verify requires approval（范围：verify, pytest test_calc.py）",
      "weight": 2,
      "advice_input": {}
    },
    {
      "seq": 52,
      "kind": "tool_receipt",
      "text": "test -> timeout: 测试执行超时 (60s): 'C:\\Python314\\python.exe' -m pytest",
      "weight": 3,
      "advice_input": {
        "status": "timeout",
        "error": "测试执行超时 (60s): 'C:\\Python314\\python.exe' -m pytest"
      }
    }
  ],
  "proof": {},
  "next_step": "The call timed out.  Do not repeat it unchanged: narrow the target (one file, a smaller range) or use a cheaper check.",
  "hidden_facts": 0
}
```
