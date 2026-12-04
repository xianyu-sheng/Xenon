# 受控复现：#508 的 20% 是怎么丢的

日期：2026-12-03。对象：`integrations/pi/xenon-trace/index.js` 的恢复路径。

## 1. 现场的读数（真实会话，无法复跑）

```text
225 次调用：51 条只有开始、49 条只有结果
51 个孤儿开始里，51 个在 Pi 自己的日志里有结果
```

工具都返回了，事件没送进来。但真实会话是一次性的，不能反复跑，所以先做受控复现。

## 2. 复现装置

- `fake-xenon.mjs`：冒充 `xenon record`，按真规矩写 `trace-<session>.jsonl`，
  可以指定「写满 N 行后以某退出码死掉」；
- `drive.mjs`：假 `pi` 对象，发 `session_start` → 3 对串行调用 → 3 个并发调用
  （先发 3 个 `tool_call`，再倒序回 `tool_result`）→ `session_shutdown`；
- 适配器用**逐字节相同**的副本，只替换 spawn 那一行（Windows 不能直接 exec `.mjs`）。
  这一点在测试里有一条断言盯着。

## 3. 修复前

| 场景 | 记录 | gap | 异常 |
|---|---|---|---|
| 正常 | 12/12 | 0 | 无 |
| 子进程写 1 行后 exit 3（锁被占） | 1/12 | **0** | `ReferenceError: scheduleFlush is not defined` |
| 子进程写 1 行后正常退出 | 2/12 | **0** | 无（静默丢） |

两个失败场景都**没有留下任何 gap**。`#496` 的不变量是「fail-open 但必须留
`trace_gap`，不许靠沉默撒谎」——注释里写了，代码里没实现。

## 4. 根因三层

1. **三个未定义标识符**：`scheduleFlush`、`sendRaw`、`misses`。
   `send()` 在 `child` 为空时把事件塞进缓冲，然后**没有任何东西会回来取**。
2. **重连时丢弃缓冲**：`flush()` 把 `buffered.length` 报成 missed，然后把缓冲清空——
   既宣布丢了，又真的丢了。
3. **最隐蔽的一层：`stdin.write` 是异步的**。字节进了管道就算「成功」，
   录制品随后死掉，回调照样触发、不抛错、缓冲是空的。实测 12 条只落 1 条，
   而适配器这边**毫无察觉**。

## 5. 修法：用账本自己当回执

前两层是补上定义与顺序；第三层没法靠 write 回调解决，所以换成**交叉核对**：

```js
// 我发了多少行（sentTotal） vs 账本实际多了多少行（recordedLines - baseline）
const missing = sentTotal - Math.max(0, recordedLines() - baselineLines);
if (missing > 0) declareGap("recorder exited before writing everything", missing);
```

- 触发点在 `exit` 与 `session_shutdown`（后者等 50ms 让管道排空再数）；
- `declareGap` 写 sidecar `trace-<session>.gaps.jsonl`，**正是 `xenon closure`
  已经在读的格式**，所以不需要新通道；
- 会话名按 `trace_path` 的规则净化（`a/b c` → `a-b-c`），否则 sidecar 会写到别的目录，
  `closure` 永远读不到——这条也有测试。

## 6. 修复后

| 场景 | 记录 | sidecar gap |
|---|---|---|
| 正常 | 12/12 | 无 |
| exit 3 | 1/12 | `recorder exited before writing everything (11 event(s) not recorded)` |
| 正常退出 | 1/12 | 同上（11） |
| **真录制品**（`xenon.exe record`） | 12/12 | 无 |

## 7. 测试与 CI

`integrations/pi/xenon-trace/test/adapter.test.mjs`（`node --test`，6 条）：

1. 副本与源文件只差 spawn 那一行；
2. 正常路径 3 对全落、无 gap；
3. 中途死 → gap 计数正确；
4. exit 3 → 同样是 gap、不崩；
5. 会话名带 `/` 时 sidecar 的落点正确；
6. **跨语言契约**：JS 这边的净化规则与 `xenon/trace.py: trace_path` 一致。

CI 新增 `pi-tee` 作业（Node 20，5 分钟），因为这是唯一替别的 harness 记录的东西，
它的恢复路径出错时，记录会安静地变得不真。

## 8. 边界

- `sentTotal - written` 只能证明「文件里少了几行」，不能证明「哪几行」；
  报告里说的是数量，不是内容。
- 遗留的真实会话（51/49）不会因此变好；它们只是从此**会被数出来**。
