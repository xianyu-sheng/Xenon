# 沙箱后端：能力、限制与配置

Xenon 会执行命令。**默认后端不是安全边界**——这一点必须先说清楚，否则「沙箱」这个词会替我们
承诺做不到的事。

## 三个后端

| `XENON_SANDBOX` | 隔离 | 需要什么 | 默认 |
|---|---|---|---|
| `process`（缺省） | **无**。同进程 + 路径围栏，防误伤，不防恶意 | 无 | ✅ |
| `docker` | 容器：`--rm -i --cap-drop ALL --security-opt no-new-privileges`，默认 `--network none` | 可用的 docker CLI + daemon | — |
| `wsl` | WSL 发行版里执行 | `wsl.exe` 且至少一个发行版 | — |

配置的后端**不可用时 fail-closed**：`SandboxUnavailable` 直接报错，并带上探测出来的原因
（`docker info` 的输出片段、WSL 无发行版等），不会静默回退到 `process`。

## 配置

```bash
# 环境变量（无配置对象的入口，如 mcp-serve）
XENON_SANDBOX=docker
XENON_SANDBOX_IMAGE=python:3.12-slim      # 默认 python:3.12-slim
XENON_SANDBOX_NETWORK=1                   # 默认关网；设 1 才给容器网络
XENON_SANDBOX_WORKDIR=/work               # 容器内工作目录，默认 /work
```

配置文件项与上面同名（`spec_from_config()` 读取），优先级：显式传参 > 配置文件 > 环境变量。

## 探测与自述

```python
from xenon.sandbox.backends import describe, spec_from_env

describe(spec_from_env())
# {'backend': 'process', 'available': True, 'isolation': 'none',
#  'note': 'in-process fences only; not a security boundary', 'network': True}
```

`describe()` 回答的是「现在这个后端能做什么」，不是「我们希望它能做什么」。探测结果短暂缓存
（`docker info` 要一次往返），`unavailable_reason` 说明为什么不可用。

## 限制（如实标注）

- `process`：路径围栏 + 审批，能挡「手滑」，挡不住「恶意」。不要用它跑不可信代码。
- `docker`：只挂载工作区；容器内是镜像里的用户（不注入宿主凭据）；默认断网。
  但**镜像本身**、卷挂载方式、以及宿主 docker 的权限仍是风险面——「隔离」取决于这些配置。
- `wsl`：共享宿主文件系统语义，换行/编码差异真实存在（`wsl.exe` 输出可能是 UTF-16，
  见 `_decode_wsl`）。
- 三个后端都**不**改变审批/权限语义：沙箱是纵深防御的一层，不是许可。

## 与审批的关系

沙箱决定「命令在哪跑」，审批决定「要不要跑」。两者正交：

- `read-only` 权限下，写命令在任何后端都不会执行（策略先拒）；
- `auto-edit` 下，命令进沙箱，`bash` 仍需按策略判定；
- 沙箱不可用**不会**把任务降级成「直接在宿主跑」——它会让任务失败，并说明原因。

## 测试现状

`tests/test_sandbox_backends.py`（含 `XENON_SANDBOX=wsl` 分支）、
`tests/test_sandbox_backend_probe.py`、`tests/test_sandbox_seam.py` 覆盖接口、探测与
fail-closed 分支，全部用 mock CLI，**不需要**真实的 docker/WSL。

真实的端到端验收（在装了 Docker/WSL 的机器上跑「读 → 写 → 测试」，确认路径映射、
非 root、`--network none` 生效）尚未做，跟踪在 #430。
