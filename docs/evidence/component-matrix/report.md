# 组件真实任务矩阵

- 时间：2026-12-07 10:48:43
- 模型：`deepseek/deepseek-flash`
- 入口：`node frontend/dist/cli.js`（真实 ConPTY，auto-edit）
- 结果：**74/75 PASS**
- 用时合计：485.0s · token 合计：232,858

## 组件用时与证据

| 场景 | 用时 | tokens | 工具 | 证据 | accepted | 账本 |
|---|---|---|---|---|---|---|
| read | 17.6s | 15,494 | read | partial | True | repl-dd2e6292bb6b.jsonl |
| write | 112.3s | 73,391 | apply_patch, bash, test, test, test, read, test | contradicted | True | repl-5be5ac61096a.jsonl |
| bugfix | 37.2s | 18,463 | read, read, read, apply_patch, test, finalizer | verified | True | repl-ef83e45fd106.jsonl |
| commands | 29.2s | 0 | - | unverified | None | chat-969ef8bd90eb.jsonl |
| plan | 36.5s | 8,293 | apply_patch, test, test, test, finalizer | verified | True | repl-df2dfd6eeaa7.jsonl |
| session | 29.0s | 0 | - | unverified | None | chat-e58d5672f927.jsonl |
| mcp | 23.5s | 10,553 | train:query_trains | partial | True | repl-72eba81faefa.jsonl |
| cancel | 22.5s | 7,568 | - | - | None | repl-c1bc1f07f208.jsonl |
| refactor | 78.2s | 59,031 | read, read, read, search, apply_patch, apply_patch, apply_patch, read, apply_patch, read, apply_patch, test, search, read, read, apply_patch, read, apply_patch, test, finalizer | verified | True | repl-c3a2d8b8f21a.jsonl |
| realbug | 46.1s | 21,738 | read, read, read, test, test, read, apply_patch, test, bash, finalizer | verified | True | repl-97a620fe8845.jsonl |
| longsession | 52.9s | 18,327 | apply_patch, test, finalizer | verified | True | repl-a705ed65d350.jsonl |

## 检查项

| 检查项 | 结果 | 说明 |
|---|---|---|
| read: turn finished | PASS |  |
| read: no approval needed | PASS | 0 |
| read: answer quotes the file | PASS |  |
| read: read receipt exists | PASS |  |
| read: evidence reported | PASS |  |
| read: no unmet debt | PASS |  |
| write: turn finished | PASS |  |
| write: an approval was exercised | PASS | 5 |
| write: hello.py written with print(246) | PASS |  |
| write: shell receipt carries the output | PASS | 246 246 246 246 246 |
| write: no unmet debt | FAIL |  |
| bugfix: turn finished | PASS |  |
| bugfix: add returns the sum | PASS | def add(a, b): return a + b |
| bugfix: test file untouched | PASS |  |
| bugfix: pytest passes | PASS | [100%] 1 passed in 0.01s |
| bugfix: the model ran the tests | PASS | . |
| bugfix: no unmet debt | PASS |  |
| commands: /cost answers | PASS |  |
| commands: /cache answers | PASS |  |
| commands: /context answers | PASS |  |
| commands: /mode answers | PASS |  |
| commands: /tools answers | PASS |  |
| commands: /memory lessons answers | PASS |  |
| commands: /permissions answers | PASS |  |
| commands: no unknown command | PASS |  |
| commands: exit prints the saving report | PASS |  |
| plan: plan mode opened | PASS |  |
| plan: plan-only turn finished | PASS |  |
| plan: plan-only asked no write approval | PASS | 0 |
| plan: the write was deferred | PASS |  |
| plan: /plan status reports a pending plan | PASS |  |
| plan: /plan approve ran the plan | PASS |  |
| plan: output exists with the token | PASS |  |
| plan: plan events recorded | PASS | plan_accepted,plan_approved,plan_proposed |
| session: saved | PASS |  |
| session: --resume reports the restored session | PASS |  |
| session: the saved conversation is rendered | PASS |  |
| session: answer comes from the restored history | PASS |  |
| session: resumed turn finished | PASS |  |
| mcp: server added | PASS |  |
| mcp: tool discovered | PASS |  |
| mcp: turn finished | PASS |  |
| mcp: the tool was called | PASS | ['train:query_trains'] |
| mcp: answer carries real train data | PASS |  |
| mcp: tools survive a restart | PASS |  |
| cancel: approval appeared and was approved | PASS |  |
| cancel: Ctrl+C reports a cancellation | PASS | 取消 |
| cancel: the REPL still answers commands | PASS |  |
| dashboard: startup line shown | PASS |  |
| dashboard: URL and token parsed | PASS |  |
| dashboard: no token is rejected | PASS | 401 |
| dashboard: /api/state renders with the token | PASS |  |
| dashboard: snapshot has state | PASS |  |
| dashboard: dashboard.snapshot query answers | PASS |  |
| refactor: turn finished | PASS |  |
| refactor: models.py renamed | PASS | def bracket(name): return f"[{name}]" |
| refactor: render.py updated | PASS | from app.models import bracket def render(items): retu |
| refactor: report.py updated | PASS | from app.models import bracket def header(name): retur |
| refactor: test files untouched | PASS |  |
| refactor: pytest passes | PASS | [100%] 2 passed in 0.02s |
| refactor: no unmet debt | PASS |  |
| realbug: turn finished | PASS |  |
| realbug: total sums quantities | PASS | f add(self, name, qty): self.items[name] = self.items.get(name, 0) + qty def total(self): return sum(self.items.values()) # 修复：累加数量而不是名字长度 |
| realbug: test files untouched | PASS |  |
| realbug: pytest passes | PASS | [100%] 2 passed in 0.01s |
| realbug: no unmet debt | PASS |  |
| longsession: turn1 finished | PASS |  |
| longsession: turn2 finished | PASS |  |
| longsession: turn3 finished | PASS |  |
| longsession: lib.py has greet | PASS |  |
| longsession: lib.py has farewell | PASS | def greet(): return 'hello, ALPHA-8841' def farewell(): return 'bye, BRAVO-2277' |
| longsession: lib.py hardcodes both constants | PASS | def greet(): return 'hello, ALPHA-8841' def farewell(): return 'bye, BRAVO-2277' |
| longsession: main.py imports both | PASS | from lib import greet, farewell print(greet()) print(farewell()) |
| longsession: answer carries both outputs | PASS | 已创建 main.py，内容为： from lib import greet, farewell print(greet()) print(farewell()) 运行 `python main |
| longsession: no unmet debt | PASS |  |
