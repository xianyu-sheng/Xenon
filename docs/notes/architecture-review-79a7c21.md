# Xenon 架构减负审查

基线为 `79a7c21`。本轮目标是让一次审计只加载所需的组件，并让普通执行与计划续跑共用同一套会话规则。

## 范围与证据

统计 Git 跟踪的 .py、.ts、.tsx、.js、.mjs 和 .vue 源文件，包含注释和空行，
排除构建目录中未跟踪的产物。重点检查 Python 产品代码，前端、文档示例和集成按目录统计。
未对每个文件逐行做人工审阅。

| 目录 | 文件 | 行 |
|---|---:|---:|
| xenon | 258 | 100,669 |
| tests | 353 | 92,152 |
| frontend | 25 | 7,381 |
| docs 中的示例与脚本 | 61 | 7,361 |
| evals | 32 | 6,719 |
| scripts | 33 | 5,724 |
| integrations | 7 | 896 |

在 xenon 下用 Python 3.12 的 ast.walk 遍历同步和异步函数，按 end_lineno - lineno + 1
筛选至少 10 行的定义。直接比较 ast.dump，保留函数名与参数名，忽略源位置。
只有一组完全相同的定义，即 runtime_adapter.py 中两个嵌套的 _attach。
这个方法会漏掉换名、控制流近似和跨函数重复。函数行数用于定位复核点，不能单独作为拆分依据。

## 本轮改动

- 普通任务与审批后续跑共用 _prepare_turn 和 _turn_controls。前者在共享工具清单的同时为每轮分配新 ID，
  每轮只消费一次授权。后者管理监听、取消和日志。原先普通任务在准备上下文时抛错会绕过监听器清理，
  现在准备阶段也在清理范围内。审批的执行等级恢复和普通任务的状态栏仍各自处理。
- MCP 首次收到检查点请求时才构造 Checkpoints。跨进程文件锁移入 utils，保留 memory.locking 导入路径。
  Pi、Codex 和 Claude Code 的事件格式留在 integrations。没有增加工具、运行时依赖或新配置项。

| 独立 Python 进程中已加载的 xenon 子模块 | 基线 | 改后 |
|---|---:|---:|
| 创建 McpServer 后 | 36 | 16 |
| 首次内存检查点后 | 36 | 27 |
| 其中 memory 子模块 | 9 | 0 |

从仓库根目录在两个版本各运行一次下列代码。数字会随环境变化，测试只约束依赖边界。
这项测量不代表耗时、安装大小或常驻内存的降幅。

```python
import sys
from xenon.mcp.server import McpServer

server = McpServer(workspace=".")
def count():
    modules = [name for name in sys.modules if name.startswith("xenon.")]
    print(len(modules), sum(name.startswith("xenon.memory") for name in modules))

count()
server.dispatch("xenon_verify", dict(checkpoint="start",
    claims=[dict(target="xenon/main.py", expected_text="cli")]))
count()
```

## 后续按风险排序

1. kernel/runtime.py 共 4,750 行。先给 336 行的 _finish 建立事件顺序对照，覆盖预审、交付、
   复审和回滚。先提取无副作用的重试判断，比较重构前后的结论、事件顺序和实际写入次数。
   预审和复审读取的是不同时间点的事实，不能直接合并。
2. nodes/tool_executor.py 的 execute 有 660 行，repl/turn_flow.py 的 _handle_chat 有 618 行。
   先用异常、取消及重试案例固定可观察行为，再逐个提取输出整理逻辑，保留执行与清理的顺序。
3. external.py 的 1,553 行覆盖记录读取、声明提取、比对、脱敏和展示。若新增输出格式，
   先把展示函数移出，保留现有导入路径。用同一份输入比较 JSON、终端及评论输出，避免形成第二套判定逻辑。
4. jedi 仅由 utils/lsp_provider.py 导入，调用点在 LSP 工具内。可先在独立环境验证不安装它时
   审计和回放是否完整，再考虑可选依赖。暂时保留默认安装契约。不增加多语言解析框架或单独的时间线服务。
