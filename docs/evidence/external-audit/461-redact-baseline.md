# #461 外部审计路径脱敏验证

## 修复前

在上游 `main` 的 `3a3f98e` 上，用构造的 Claude Code 会话和临时 Git 仓库运行 `xenon audit-external`。样本里有一条获佐证的工作区内声明、两条工作区外声明，以及一个与审计目录不同的会话目录。

默认 Markdown 输出节选

```text
- `src/MixedCase.py`
- `docs/Missing.py` — 日志声明的工作区是 /home/xenon461-demo/other-repo，不是审计的这一个；这条是相对路径，无法对应到磁盘
- `/home/xenon461-demo/private.py` — 不在审计工作区内，无法核验
- `/opt/xenon461-private/outside.py` — 不在审计工作区内，无法核验
```

JSON 的 `delivery.out_of_scope_paths` 同样包含 `/home/xenon461-demo/private.py` 和 `/opt/xenon461-private/outside.py`。`limits.declared_workspace` 和核验原因也包含 `/home/xenon461-demo/other-repo`。

两种格式加 `--redact` 均以状态码 `2` 退出。

```text
xenon: error: unrecognized arguments: --redact
```

最初的四个复现用例跑出了 `2 failed, 2 passed`。失败来自两条启用 `--redact` 的用例。

## 修复后

用临时 Git 仓库和构造会话实际运行 CLI。同一份会话在上游基线与修复版本的默认 Markdown、JSON 和 PR 评论输出逐字节一致。

启用 `--redact` 后，home 下的样本路径显示为 `~/xenon461-demo/private.py`，其他绝对路径显示为短摘要。说明文字里重复出现的目录使用同一个摘要，`src/MixedCase.py` 逐字保留。判定仍为 `partial`。 [Markdown 样本](461-redact.audit.md) · [JSON 样本](461-redact.audit.json)

用例覆盖 CLI 参数解析、Markdown、JSON、写入 PR 评论文件、默认报告字节快照及摘要碰撞时的判定。

```bash
python -m pytest tests/test_external_audit.py -k 'path_display or upstream_snapshot or redact_paths' -q --tb=short
```
