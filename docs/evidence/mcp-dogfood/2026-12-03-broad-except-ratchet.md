# 守卫数的是「沉默」，不是「宽」

日期：2026-12-03。`#122` 第三批。

## 发现：ratchet 量错了对象

准备收窄 `frontend/`（47 条）时先摸了摸：**47 条里 47 条都已经写了
`# noqa: BLE001 — 理由`**（「一个面板不能把会话弄死」）。它们不是待清理的债，
是**故意的宽**。收窄它们反而错。

于是量了全仓：

```text
elsewhere 合计 361：有理由 181 / 无理由 180
```

守卫当时数的是**原始宽 catch 总数**，于是「诚实地说为什么」和「偷偷忽略」
算作同一类。这条规则惩罚了正确行为——正是守卫本该防的那种错。

## 改法

`elsewhere` 与 `core` 同规则：**只数没理由的**。ratchet 从 361 → 180
（替换成实际测量值，而不是拍脑袋），并通过注释说明为什么换口径。

```text
broad-except guard OK: core 99 all justified; elsewhere 198 justified, 155/180 silent
```

## 这一批实际改了什么

| 文件 | 收窄 | 说明理由 |
|---|---|---|
| `repl/graceful_restart.py` | 1（`json.load` → `OSError, ValueError`） | 10（关机/恢复的 best-effort 路径） |
| `repl/library.py` | 9（stat/write/json/yaml 的确定异常） | 6（网络栈、第三方 payload、可选缓存） |

ratchet 180 → **155**。

## 两条经验

1. **守卫的统计口径要和它声称的目标一致**。「宽 catch 有害」的真实含义是
   「没人说得清的宽 catch 有害」；数原始数量只会逼人写更少的话。
2. 收窄前先看上下文。`frontend` 那 47 条如果按数量当成债清掉，会把
   「面板失败不能拖垮会话」这个正确设计拆了。
