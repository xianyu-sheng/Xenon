# 平台信号：#119 的前提与做法

日期：2026-12-02。处理 #119「make the Windows/macOS story real」。

## 前提核查

#119 的本机基线写的是：「Windows 11、非管理员、Python 3.14：52 failed + 4 errors（3078 passed）」。

在本机（Windows、Python **3.12.4**、同样是非管理员）跑全量离线套件：

```text
4551 passed, 63 skipped, 39 deselected in 218s
```

**3.14 上的那 52 个失败在 3.12 上不复现。** 所以这条 issue 的「已知 Windows 基线失败」部分已经过期；
仍然成立的是后半句——**冒烟腿只跑 4 个文件，绿灯说明不了平台状况**。

## 做法

1. **冒烟按轴挑文件，不按方便**：路径/符号链接、子进程引号、编码、原子写、适配器、后端探测。
   本地实测（Windows）：`145 passed, 3 skipped, 22s`；3 个 skip 是能力探测（符号链接缺权限），
   带原因打印（`-rs`）。
2. **加 `platform-full`**：Windows + macOS 跑**全量**离线套件，`schedule`（每周一）+ `workflow_dispatch`。
   它不进每个 PR 的门禁——那只是把合并变慢，而这条 issue 要的是「可信的绿灯」，
   可信不等于每次都要付费。唯一排除的是 `test_cached_startup_is_fast`（共享机器冷启动计时＝噪声）。
3. **把「哪个绿灯说明什么」写进 `docs/DEVELOPMENT.md`**，否则半年后没人知道 `platform-smoke`
   只覆盖 12 个文件。

## 为什么不直接在 PR 上跑全量 Windows

- Windows 全量约 4–10 分钟（本机 218s，GitHub runner 更慢），×2 平台；
- 一次 PR 已经跑 3 个 Python 版本的 Linux 全量——平台问题的形状是「慢、偶发、与代码分支无关」，
  正好适合定期跑而不是每次跑；
- 如果将来出现只在 Windows 复现的产品 bug，那时再把它提进 PR 门禁，并把触发条件写清（路径过滤）。

## 判断

平台信号的可信度不是「跑得多」，是**说清楚每个绿灯覆盖什么**。这次三件事都围着这句话：
按轴选文件、加全量定期、把覆盖范围写进文档。
