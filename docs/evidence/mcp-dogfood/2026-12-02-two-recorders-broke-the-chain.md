# 第一次真实收尾就翻出两个缺陷：多 writer 打断哈希链

日期：2026-12-02。这是留痕层（#496）的第一次真实会话收尾，用 `xenon closure` 自查。

## 第一次运行的输出现场

```text
会话      01a230bf-… · 24 次调用 · 判定：不一致
未收尾   7 次调用只有开始没有结果（可能是崩溃）
无来源   5 条结果没有对应的开始
变了没调用  2 个路径，没有任何调用提到：CHANGELOG.md / docs/…-base-is-head.md
```

`orphans` 和 `orphan_results` **同时**出现，而且调用 id 对不上——
先查 Pi 的会话日志：1136 次 toolCall / 1135 次 toolResult，配对完整，
**不是 Pi 丢事件**。

## 复现（两个进程同时喂同一个 session）

```text
期望 100 start + 100 end
实际 93 start + 99 end           ← 8 条静默消失
第二次实验：进程 A 直接崩（Traceback），账本里出现一行**半截 JSON**
```

根因：账本的设计规则是**一个 task 一个 writer**（`Ledger._refresh_tail_if_moved`
的注释里就写着），而 tee 允许「同一会话的第二个窗口」再起一个 recorder。
两个 `O_APPEND` 的写者交错，`seq`/`prev_hash` 各自计算，结果是整行丢失或半行。

## 修法

1. **会话级排他锁**（`TraceRecorder` 持有 `trace-<session>.lock`，`msvcrt`/`fcntl`），
   第二个 recorder 抛 `TraceBusy`，`xenon record` 退出码 **3**；
2. **输掉的一方不许消失**：把「我这个窗口没能记录」写进 sidecar
   `trace-<session>.gaps.jsonl`，`closure` 会把它并进 `gaps`；
3. 适配器看到退出码 3 就**停止重试**（否则每个工具调用都会缓冲、每 2 秒重连一次，
   在用户眼里就是「Pi 变卡了」）。

## 复现验证（修后）

```text
A exit=0   写入 50 start + 50 end（物理 100 行，全部可解析）
B exit=3   record: another recorder owns trace-race.lock
sidecar    {"session":"race","reason":"another recorder owns trace-race.lock",…}
```

## 另一个缺陷：参数截断造成的假「变了没调用」

`CHANGELOG.md` 和证据文件被判为「没有任何调用提到」，但它们是同一条 `python - <<`
命令写的——只是**命令文本超过 2000 字符被截断**，路径落在被砍掉的尾巴里。

这是「看不见」的第三种形状：不是没记录，是记录被截断了而报告不知道。
修法不是把上限调大（永远有更长的命令），而是让截断**可被识别**：
`args.command__truncated` 已经记录了原长度，`closure` 在存在截断调用时
应把「没匹配上」降级为「可能在被截断的部分里」，而不是断言「没有调用解释」。

## 教训

- 自己在#496 里写「记录必须是执行的副作用」，但**没有规定「每个会话只能有一个记录者」**——
  副作用也会打架。
- 三条不撒谎规则（幂等 / orphan / gap）都是对的，唯独没覆盖「写者不止一个」。
  真实会话第一小时就把它暴露了，说明 dogfood 的顺序是对的：先记录，再自审。

## 后续：两条「报告自己的错」的修复

这一场的收尾报告还暴露了两个**误报**，修法都是「把看不见变成可见」，不是调参：

| 现象 | 真实原因 | 现在 |
|---|---|---|
| 3 次真实 `edit` 被判「说改了没变」 | 参数是 `D:/Xenon/xenon/trace.py`，git 报 `xenon/trace.py`，直接比永远不等 | 先按工作区归一化再比 |
| `CHANGELOG.md` 等被判「没有调用提到」 | 命令文本超过 2000 字符被截断，路径落在被砍的尾巴里 | 进 `possibly_in_truncated_args` + 报 `truncated_calls` |

第二条是关键取舍：**「没匹配上」和「没读全」不是一回事**。前者可以下结论，
后者只能报告「这块没读」。工具越是想给出确定答案，越要在这里退一步。
