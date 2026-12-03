# 没人可问，不等于拒绝整个任务

日期：2026-12-03。对象：`auto-edit` 下「改对了、只差跑测试」却 `blocked` 的路径。

## 1. 观测：本机未交付的忙碌任务，23/24 是这个原因

260 份账本（`~/.xenon/ledger/task-*.jsonl`）：

```text
≥6 次工具调用的「忙碌任务」101 个：交付 77 · 未交付 24
未交付的 24 个里，最后状态是 blocked 的：23 个
```

同一条任务、同一个模型，`--permission auto-edit` 连跑两次都在同一处停住：

```text
policy_decision: capability=verify cause=permission_denied reason="verify requires a grant"
policy_decision: cause=needs_approver reason="no interactive terminal; re-run with
                 --permission bypass or from a TTY"
state_transition: running → blocked
finalized: blocked evidence=abstained
```

进去看动作序列：两个文件都改对了，后面只剩跑测试。

## 2. 两个独立缺陷

### (a) 没人可问，被当成「任务失败」

`_request_escalation()` 里：

```python
if self._approval is None:
    return _refuse("escalation needs an approver: ...")   # → BLOCKED / ABSTAINED
```

`_refuse` 会把整个任务标成 BLOCKED 并返回 ABSTAINED。而同一个函数上方 40 行的
#423 注释写着：「A refusal is an outcome of *this action*, not of the task.」
——同一个错，修了一半。

**「没人可问」是环境属性，不是对目标的判决。** 改法：走 `_refuse_and_continue`，
调用照样不执行、原因照样写明两种授权方式，但循环可以换个动作继续。
真人明确拒绝（`approved=False`）仍然硬停——那是决定，不是缺通道。

### (b) `test` 工具「省略 test_paths 跑全量」被自己的规则挡住

`test` 工具的 schema 写着「Omit to run the whole suite」，但策略要求
`path_targets` 非空才免审批：

```python
structured_tests = bool(path_targets) and all(inside_workspace(t) for t in path_targets)
```

于是**文档承诺的默认用法在 auto-edit 下不可执行**。模型第一次被拒后试了
`test {}`，再被拒，第 3 次撞满拒绝配额 → blocked。

改法：免审批的判据从「有没有路径」换成**参数白名单**：

```python
_STRUCTURED_VERIFY_KEYS = {"test_paths", "test_args", "test_framework", "timeout"}
_VERIFY_COMMAND_KEYS   = {"command", "action", "test_command", "git_command"}
```

只有参数全在结构化集合里、且 `test_framework != "custom"` 才免审批。这条不能松：
`test` 工具会把 `test_command` / `action` 当 argv 原样执行，`custom` 选择它——
所以带这些参数的调用是**穿着 test 名字的命令**，仍要审批。

### (c) 顺带：拒绝文案只说了墙，没说门

`verify requires a grant` → `verify requires a grant; run the structured `test` tool
(no `command` parameter) instead of a command`。实测模型被拒一次后就改用了 `test`。

## 3. 改后实测

同一条任务、同一条命令、`--permission auto-edit`、无 bypass：

```text
policy: veto verify requires a grant; run the structured `test` tool ...
tool:   test {}
finalized evidence=verified sha=c2a40af9c688
```

动作序列：读两个文件 → 两次 `apply_patch` → `test {}` → 交付并 `verified`。
没有 `--permission bypass`，没有审批人，没有 abstained。

## 4. 边界

- `shell` + `python -m pytest` 在 auto-edit 下**仍然**被拒（设计如此：命令不是
  白名单词汇，`pytest` 这个词表会漂）。现在它能走 `test` 工具，这不是绕过审批，
  是用工具自己的结构化参数。
- 真人明确拒绝、以及「批准了但无法绑定到目标」仍然 fail-closed 硬停。
- 拒绝配额（3 次）不变：一直要同一个不可执行的动作仍然会停。

## 复现

```console
$ xenon exec "<task>" --workspace <repo> --max-steps 8 --permission auto-edit
```
