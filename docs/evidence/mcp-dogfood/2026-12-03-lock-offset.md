# 锁写对了，但锁在了错误的字节上

日期：2026-12-03。留痕层第二次真实验收（重启后）。

## 现象

重启后记录继续，但配对仍然错：7 次调用 / 5 条结果 → 4 个孤儿 + 2 条无来源。
上一轮刚为「两个 writer」加了会话级排他锁，单元测试（注入假模块）也过了。

## 根因

```python
handle = open(path, "a+b")   # 文件位置在 EOF
msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)   # 从当前位置锁 1 字节
```

`msvcrt.locking` 锁的是**当前偏移开始的字节区间**。`a+b` 把位置停在文件末尾，
于是两个进程各自锁了**不同字节**——都成功，锁等于不存在。

POSIX 的 `flock` 锁整文件，所以在 Linux 上永远不会暴露；Windows 上只有
真跑两个进程才看得见。这正是「单元测试用假模块」覆盖不到的那一类：
**假模块验证了调用序列，验证不了操作系统语义。**

## 修

```python
handle = open(path, "a+b")
handle.seek(0)                 # 先回到 0，再锁
msvcrt.locking(..., LK_NBLCK, 1)
```

复现验证（两个进程同时喂 30 对事件）：

```text
A exit=3   record: another recorder owns trace-race2.lock
B exit=0   60 行，全部可解析
```

## 顺带修的两个沉默点

1. **子进程被杀后不重生**：`stdin` 的 `EPIPE` 是异步事件，之前只把 `child = null`，
   没有安排重试，于是这一场剩下的所有调用都不会再被记录。现在 `error` 也触发 flush 重试。
2. **退出码 3 被当成永久禁用**：如果锁被一个被杀进程遗留（Windows 上释放有延迟），
   适配器会永久沉默。改成 60 秒退避重试，自愈优先于「永不重试」。

## 教训

锁定正确性不能靠「调用了几次 locking」来证明，要验证**位置/范围**语义。
测试里加了一条 `assert handle.tell() == 0`，它抓不住所有问题，但抓住这一次的。
