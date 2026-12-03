# 给分母做一次体检：260 份账本里真正的失败

日期：2026-12-03。`#511` 之后继续追「还有哪些未交付」。

## 1. 第一次算错：分母混了测试夹具

把 260 份账本一起算，得到「24 个忙碌未交付，23 个 blocked」。按 workspace 分开后：

```text
test（Temp/xenon-e2e-*）：226 份 · 交付 135（60%）
real（真实工作区）：       37 份 · 交付  26（70%）
```

绝大多数「未交付」是 e2e 夹具**故意**造的失败（`stray-change-reported`、
`/nonexistent/path/xyz.py`、`echo hi`）。把这些算进产品交付率，等于用测试失败
去证明产品有病。

## 2. 真实工作区的 11 个未交付

```text
3 × 我自己的实验任务          → #511 已修（blocked → verified，见同日另一份证据）
2 × auto-edit 冒烟（修复前）   → 同上
4 × C:\tmp\dogfood-hard\repo* → 2026-11-04，0 次工具调用，首动作 shell 被拒
1 × "只回复两个字：可以"        → strategy error，2026-12-01 17:25
1 × semantic claim 需要 binder
```

**其中 6 份是当月之前或上个版本的产物。**判据只能靠文件 mtime + `git log`：
`strategy error` 缺细节的问题正是 `#477`（2026-12-01）修的，但账本里没有版本号，
没法从记录本身判断某个失败是否还在当前版本上。

## 3. 记录层的缺口：账本不知道自己是谁写的

```text
task_started payload = {objective, user_objective, workspace, mode, constraints,
                        parent_task_id, batch_id, session_id}
schema_version       = "ledger/v1"   ← 所有版本都一样
```

「这个错还在不在」这个问题，本该由账本自己回答。于是加了 `producer`：

```json
"producer": {"app": "1.1.1", "python": "3.12", "platform": "win32"}
```

- 只在 `task_started` 写一次，很小，不参与任何判定；
- `platform` 有实际用处：本仓有 Windows 独有缺陷（`msvcrt` 锁、路径分隔符），
  没有它这些缺陷在账本里是隐形的；
- `xenon stats` 多一行「产出者」，但**只有在窗口里存在标注过的账本时才打印**——
  全遗留窗口不该长出一条永远写「unknown」的行。

## 4. 这次审计用到的判据（可复用）

1. **先分分母**：夹具 ≠ 产品。workspace 里含 `Temp`/`xenon-e2e` 的一律另算。
2. **再分版本**：没有版本号的账本，用 mtime + `git log -S` 反推。
3. **最后看动作序列**：0 次工具调用的「未交付」和「改了 20 次没交付」不是一类问题。

按这三条，`#511` 之后真实工作区里**没有可复现的活跃失败模式**——剩下的都是
旧版本产物或我自己造的场景。这不等于没问题，只等于**当前证据不支持再修哪一处**。
