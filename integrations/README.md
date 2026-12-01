# integrations/ — Xenon 在别的 agent 里

这里放的是「**让别人用上 Xenon**」的东西，不是 Xenon 本身。

| 目录 | 是什么 | 状态 |
| --- | --- | --- |
| [`dsh-plugin-xenon`](dsh-plugin-xenon/) | DeepSeek Harness 的 bundle：装一次就把 Xenon 注册成 MCP server | 可装（纯配置，无运行时代码） |
| [`dsh-market`](dsh-market/) | 上面那个 bundle 的**插件市场索引**（DSH 的 Discover 页读它） | 格式已用 DSH 自己的校验器验过 |

设计上只有一条规矩：**这里的东西不许复制 Xenon 的判定逻辑**。
它就是一层接线——插件市场索引、bundle 配置、安装说明；判定永远在 `xenon/` 里，
这样上游改版本时坏的是接线，不是判断。
