# Codex 和 Claude Code 的可选命令钩子

这是按共同事件格式测试的实验性适配器。需要支持同步 PreToolUse、PostToolUse 以及稳定
tool_use_id 的客户端。具体可用事件取决于版本，未进行真人登录的模型会话测试。
脚本复用只读 Xenon MCP 处理逻辑，无需常驻服务。请使用已安装本仓库版本的 Python。

在工作区外保存配置，例如 /opt/team/writer.json。每个并行角色单独配置，使用不同的 actor。

```json
{
  "workspace": "/opt/team/src",
  "ledgerDir": "/opt/team/evidence",
  "actor": "Writer",
  "claims": [{"target": "index.ts", "expected_text": "export const add"}]
}
```

1. 开始任务前运行 `python integrations/hooks/checkpoint.py start /opt/team/writer.json`。
   复制输出 ID 到每份配置的顶层字符串字段 `checkpointId`。所有角色使用相同的目标及顺序。
2. 把下例的 hooks 合入 Codex 的 hooks.json 或 Claude Code 的 settings.json。
   替换所有绝对路径。若客户端支持 PostToolUseFailure，也按同样方式注册该事件。
   重启客户端并按客户端要求审核钩子。仅在配置的工作区根目录匹配时采样。
3. 修改一个目标后用 `xenon replay /path/to/<ID>.jsonl` 核对前后事件，文件位于
   ledgerDir/checkpoints 下的工作区子目录。若没收到完整事件，请勿假设已覆盖。
4. 所有工具结束后运行 `python integrations/hooks/checkpoint.py finish /opt/team/writer.json`。
   未配对的调用会阻止结束，见[补记方法](../pi/xenon-checkpoints/)。

```json
{
  "hooks": {
    "PreToolUse": [{"hooks": [{"type":"command","command":"/opt/venv/bin/python /opt/Xenon/integrations/hooks/checkpoint.py hook /opt/team/writer.json"}]}],
    "PostToolUse": [{"hooks": [{"type":"command","command":"/opt/venv/bin/python /opt/Xenon/integrations/hooks/checkpoint.py hook /opt/team/writer.json"}]}]
  }
}
```

只读取事件名称、工作目录、工具名和调用编号。普通结束事件的结果记为 unknown，
失败事件记为 failed。采集异常会向 stderr 提示，原工具可继续执行。仅报告指定目标的净变化。
同一声明的 previous change 表示上次观察到变化的事件，不能推断谁删除了哪一份重复文本。
