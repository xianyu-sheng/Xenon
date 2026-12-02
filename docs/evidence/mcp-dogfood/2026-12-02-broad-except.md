# 宽异常：核心必须写理由，其余只能变小（#122）

日期：2026-12-02。

## 先量

```
$ 全仓库 except (Exception|BaseException) 计数
470
  repl 212 · frontend 47 · nodes 45 · utils 41 · harness 36
  mcp 27 · kernel 25 · tools 10 · main.py 6 · ledger 6 · engine 5 · replay 3
```

#122 的写法是「audit broad exception handling in core modules (logging first,
narrowing later)」。470 条不可能一次清完——按 212 条在 `repl/` 这个比例，
一次性审计一定会死在半路。

## 做法：核心零容忍 + 其余棘轮

**核心 = `kernel` / `mcp` / `ledger` / `harness` / `replay` / `external`（97 条）。**
这四处决定「一轮运行留下了什么记录」，宽 catch 在这里最容易把要看的失败吃掉。
规则：每一个宽 handler 必须在 `except` 行上写 `# noqa: BLE001 — <为什么宽是对的>`。

**其余 373 条**：棘轮。数量只能减不能增（`scripts/check_broad_except.py` 里的
`RATCHET = 373`）。这一条比「全部修完」有用——它挡住新增，同时允许别人顺手改。

## 这轮补了 18 条理由

`kernel/runtime.py` 1 条（`classify, then re-raise — the caller must still see it`）、
`mcp/registry.py` 5 条、`mcp/transport.py` 12 条。每条都按它**实际在做的事**写，不是模板：

```
# broad-ok: one server failing discovery must not hide the others
except Exception as e:      # registry.py

# broad-ok: a closed pipe means EOF, not a crash
except Exception:           # transport.py
```

（第一版是写成行内 `# noqa: BLE001 — …` 的，被 patch-coverage 门禁打回：给**已有**语句加注释
会被 git 认为「这行是新代码」，于是要求为一条注释写测试。理由挪到上一行即可——注释行不进覆盖率。）

核心 97/97 全部有理由。

## 守卫怎么被验证

- `scripts/check_broad_except.py`：AST 扫描，核心缺理由 → 退出 1；非核心超过棘轮 → 退出 1；
- `tests/test_broad_except_guard.py`：跑脚本（保证三平台都跑到，CI 的守卫步骤是 Linux-only），
  **并且自己构造一个违规文件验证守卫真的会报**——没人见它失败过的守卫不算守卫；
- CI：`test` 作业里多一步 `Broad-except guard`。

## 一句判断

这个 issue 真正的问题不是「有 470 个宽 catch」，是**没人知道哪些是故意的**。所以第一批交付不是
减少数量，而是让「故意的」变成可读的一句话——数量那条用棘轮挡住增长就够了。
