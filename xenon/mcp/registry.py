"""
MCP Registry — MCP 服务器注册和工具发现。

管理多个 MCP 服务器连接，统一工具命名空间。
"""

from __future__ import annotations

import logging
import re
import threading
from typing import Any

from xenon.mcp.client import MCPClient
from xenon.utils.redact import redact_text

logger = logging.getLogger(__name__)


def _validate_server_name(name: str) -> None:
    """校验 MCP 服务器名的合法性（命名空间标识符）。

    服务器名会进入两处对格式敏感的下游：
    1. 工具全局命名空间 ``{server}:{tool}``——含 ``:`` 的名字会让
       ``call_tool`` 的 ``split(":", 1)`` 路由解析产生歧义；
    2. credentials.yaml 持久化——空名/纯空白名会落盘成无法引用的条目。
    惰性模式（add_server_pending）不在注册时连接，若不在这里拦截，
    非法名字要到首次工具调用才失败，排查链路长得多。
    """
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"MCP 服务器名不能为空: {name!r}")
    if name != name.strip():
        raise ValueError(f"MCP 服务器名首尾不能含空白字符: {name!r}")
    if ":" in name:
        raise ValueError(
            f"MCP 服务器名不能包含 ':'（与工具命名空间 server:tool 冲突）: {name!r}"
        )


def _redact_text(text: str) -> str:
    """对将写入日志/错误信息的文本做脱敏。

    实现只有一份（``xenon.utils.redact``）：报告、MCP 与记忆写入面对的是
    同一种凭据，三份各自枚举的模式必然会各漏各的。
    """
    return redact_text(text)


def redact_mcp_diagnostic(text: str) -> str:
    """SSE session URLs may carry opaque credentials in arbitrary query keys."""
    safe_text = re.sub(
        r"""(https?://[^\s?'"]+)\?[^\s'"]*""", r"\1?[redacted]", text, flags=re.I
    )
    return _redact_text(safe_text)


def discovery_failure_reason(exc: Exception) -> str:
    """Reserve the empty string for successful discovery or an unknown server."""
    return redact_mcp_diagnostic(str(exc)).strip() or type(exc).__name__


class MCPRegistry:
    """MCP 服务器注册表。

    支持两种模式：
    - 即时模式：add_server() 立即启动子进程并连接
    - 惰性模式：add_server_pending() 仅存储配置，首次 discover_tools() 或
      _ensure_connected() 时才真正连接（避免启动阻塞）
    """

    def __init__(self) -> None:
        # 并发保护：REPL 主线程驱动，但 engine/base.py 与 agent_context
        # 允许跨会话/回调并发访问共享注册表（见 PromptLanes/Context 的
        # RLock 先例），对共享 hash 的所有写路径加同一把锁。
        self._lock = threading.RLock()
        # server_name -> MCPClient
        self.clients: dict[str, MCPClient] = {}
        # tool_name -> (server_name, tool_info)
        self.tool_map: dict[str, tuple[str, dict[str, Any]]] = {}
        # 惰性模式：尚未连接的服务器配置（name -> {command, args, url, env}）
        self._pending_configs: dict[str, dict[str, Any]] = {}
        # 短名歧义追踪：short_name -> 提供该短名的 server 集合。
        # 当多个 server 提供同名工具时，短名不再是可靠索引——
        # 不会被注册进 tool_map，避免隐式路由到"第一个"导致误调用。
        self._short_name_owners: dict[str, set[str]] = {}
        # 已判定为歧义的短名集合（供 call_tool 给出明确 disambiguation 提示）
        self.ambiguous_short_names: set[str] = set()
        # 最近一次连接/工具发现失败的服务器与原因（成功即清除）——调用方
        # （/mcp add、/mcp refresh、call_tool）据此报告真实失败而不是空工具集。
        self.last_discovery_errors: dict[str, str] = {}

    def add_server(
        self,
        name: str,
        command: str | None = None,
        url: str | None = None,
        args: list[str] | None = None,
        env: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> MCPClient:
        """添加 MCP 服务器。

        Args:
            name: 服务器名称（用于命名空间）
            command: stdio 模式的命令
            url: SSE 模式的 URL
            args: 命令参数
            env: 环境变量
        """
        _validate_server_name(name)
        with self._lock:
            if name in self.clients:
                logger.warning(f"MCP 服务器 '{name}' 已存在，跳过")
                return self.clients[name]

            if command:
                client = MCPClient.from_command(command, args, env, name=name)
            elif url:
                client = MCPClient.from_url(url, headers=headers, name=name)
            else:
                raise ValueError(f"MCP 服务器 '{name}' 需要 command 或 url")

            self.clients[name] = client
            self.last_discovery_errors.pop(name, None)
        logger.info(f"MCP 服务器已注册: {name}")
        return client

    def add_server_pending(
        self,
        name: str,
        command: str | None = None,
        url: str | None = None,
        args: list[str] | None = None,
        env: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        """仅存储服务器配置，不立即连接（惰性模式）。

        首次 discover_tools() 或 _ensure_connected(name) 时才真正启动子进程。
        """
        _validate_server_name(name)
        if not command and not url:
            raise ValueError(f"MCP 服务器 '{name}' 需要 command 或 url")
        with self._lock:
            if name in self.clients or name in self._pending_configs:
                logger.debug(f"MCP 服务器 '{name}' 已注册（惰性或已连接），跳过")
                return
            self._pending_configs[name] = {
                "command": command,
                "url": url,
                "args": args or [],
                "env": env,
                "headers": headers,
            }
            self.last_discovery_errors.pop(name, None)
        logger.info(f"MCP 服务器已登记（惰性）: {name}")

    def _ensure_connected(self, name: str | None = None) -> None:
        """确保指定或全部惰性服务器已连接。

        Args:
            name: 服务器名，为 None 时连接全部惰性服务器
        """
        if name and name not in self._pending_configs:
            return  # 已连接或不存在

        names_to_connect = [name] if name else list(self._pending_configs.keys())
        for n in names_to_connect:
            cfg = self._pending_configs.get(n)
            if cfg is None:
                continue
            try:
                if cfg.get("url"):
                    self.add_server(
                        n,
                        url=str(cfg["url"]),
                        headers=cfg.get("headers"),
                    )
                elif cfg.get("command"):
                    self.add_server(
                        n,
                        command=str(cfg["command"]),
                        args=[str(a) for a in cfg.get("args", [])],
                        env=cfg.get("env"),
                    )
                with self._lock:
                    self._pending_configs.pop(n, None)  # 连接成功后才移除配置
                    self.last_discovery_errors.pop(n, None)
            # broad-ok: lazy connect is best effort; the config stays for a retry
            except Exception as e:
                reason = discovery_failure_reason(e)
                logger.warning(f"惰性连接 MCP '{n}' 失败: {reason}")
                with self._lock:
                    self.last_discovery_errors[n] = reason
                # 配置保留在 _pending_configs 中，下次 discover_tools() 重试

    def has_pending_servers(self) -> bool:
        """是否有尚未连接的惰性服务器。"""
        return len(self._pending_configs) > 0

    def get_pending_server_names(self) -> list[str]:
        """返回尚未连接的惰性服务器名列表。"""
        return list(self._pending_configs.keys())

    def discovery_error(self, name: str) -> str:
        """返回服务器最近一次连接/发现失败原因；成功或未知服务器返回空串。"""
        with self._lock:
            return self.last_discovery_errors.get(name, "")

    def discovery_errors(self) -> dict[str, str]:
        """返回全部最近失败（server -> 原因）的副本。"""
        with self._lock:
            return dict(self.last_discovery_errors)

    def discover_tools(self) -> dict[str, list[dict[str, Any]]]:
        """发现所有服务器的工具（惰性服务器会自动连接）。

        统一命名空间契约：``server:tool`` 是确定性主键（始终写入 tool_map）。
        短名仅是**便利别名**，仅当该短名在全部 server 中唯一时才注册；
        若多个 server 提供同名工具（歧义），短名不注册，统一走全名，
        避免 call_tool 用短名时隐式路由到"第一个"导致误调用。
        """
        # 先连接所有惰性服务器
        self._ensure_connected()

        all_tools = {}
        with self._lock:
            # 重建追踪状态：server 增删/连接失败后，残留的短名归属
            # 会让已移除的 server 继续影响歧义判定，必须每次重算。
            # tool_map 同属共享派生态——server 工具集收缩（热更新/重连）
            # 后，只增不删会留下可路由的"幽灵工具"，必须一并重建。
            self.tool_map = {}
            self._short_name_owners = {}
            self.ambiguous_short_names = set()
            # 惰性连接失败的服务器尚未进入 clients，保留其失败原因；
            # 已连接服务器的错误在本轮结果里重新计算（成功即清除）。
            errors = {
                name: error
                for name, error in self.last_discovery_errors.items()
                if name in self._pending_configs
            }
            for server_name, client in self.clients.items():
                try:
                    tools = client.list_tools()
                    all_tools[server_name] = tools
                    errors.pop(server_name, None)
                    for tool in tools:
                        # 类型守卫：跳过不合规条目而不是 KeyError 崩掉整个发现
                        if not isinstance(tool, dict):
                            logger.warning(
                                f"MCP 服务器 '{server_name}' 返回不合规工具条目（非 dict）: {tool!r:.120}"
                            )
                            continue
                        tool_name = tool.get("name")
                        if not isinstance(tool_name, str) or not tool_name.strip():
                            logger.warning(
                                f"MCP 服务器 '{server_name}' 返回无合法 name 的工具条目，跳过"
                            )
                            continue
                        # 使用 server:tool 作为全局名称（确定性主键）
                        global_name = f"{server_name}:{tool_name}"
                        self.tool_map[global_name] = (server_name, tool)

                        # 短名歧义检测：记录每个短名由哪些 server 提供
                        owners = self._short_name_owners.setdefault(tool_name, set())
                        owners.add(server_name)
                    logger.info(f"MCP 服务器 '{server_name}': 发现 {len(tools)} 个工具")
                # broad-ok: one server failing discovery must not hide the others
                except Exception as e:
                    reason = discovery_failure_reason(e)
                    logger.warning(f"MCP 服务器 '{server_name}' 工具发现失败: {reason}")
                    errors[server_name] = reason

            # 第二遍：短名若被多个 server 提供则判定为歧义，不注册短名；
            # 短名唯一时注册为便利别名（向后兼容：LLM 可能用短名调用）。
            self.ambiguous_short_names = {
                short
                for short, owners in self._short_name_owners.items()
                if len(owners) > 1
            }
            for short in self.ambiguous_short_names:
                # 从 tool_map 移除可能残留的歧义短名（多 server 场景下
                # 保证短名绝不指向某一个 server）
                self.tool_map.pop(short, None)
            for short, owners in self._short_name_owners.items():
                if len(owners) == 1:
                    # 唯一短名：注册为别名（server 已知，直接取全名条目）
                    (single_server,) = owners
                    full = f"{single_server}:{short}"
                    entry = self.tool_map.get(full)
                    if entry is not None:
                        self.tool_map[short] = entry
            self.last_discovery_errors = errors
        return all_tools

    def call_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        context: Any = None,
    ) -> dict[str, Any]:
        """调用 MCP 工具。支持 server:tool 或直接 tool 名称。

        如果工具所在服务器尚未连接（惰性），则自动先连接。
        """
        # 歧义短名拦截：多个 server 提供同名工具时，短名不再是可靠索引。
        # 必须用 server:tool 全名调用，否则给出明确 disambiguation 提示，
        # 而不是静默路由到任一 server。
        if ":" not in tool_name and tool_name in self.ambiguous_short_names:
            owners = sorted(self._short_name_owners.get(tool_name, set()))
            raise ValueError(
                f"MCP 工具 '{tool_name}' 在多个服务器间存在歧义"
                f"（{', '.join(owners)}），请使用 'server:tool' 全名调用，"
                f"例如 '{owners[0]}:{tool_name}'"
            )

        # 尝试从 tool_map 查找
        entry = self.tool_map.get(tool_name)

        if not entry:
            # 可能是惰性服务器上尚未发现的工具——解析 server 前缀
            if ":" in tool_name:
                server_name = tool_name.split(":", 1)[0]
            else:
                server_name = tool_name

            # 如果该服务器还在 pending 状态，先连接
            if server_name in self._pending_configs:
                logger.info(f"按需连接惰性 MCP 服务器: {server_name}")
                self._ensure_connected(server_name)
                # 连接后发现工具
                self.discover_tools()
                entry = self.tool_map.get(tool_name)

            if not entry:
                # 尝试带 server 前缀
                for prefix in self.clients:
                    full_name = f"{prefix}:{tool_name}"
                    entry = self.tool_map.get(full_name)
                    if entry:
                        break

        if not entry:
            # 如果还有惰性服务器未连接，尝试连接全部后再找
            if self.has_pending_servers():
                logger.info("按需连接所有惰性 MCP 服务器...")
                self._ensure_connected()
                self.discover_tools()
                entry = self.tool_map.get(tool_name)
                if not entry and ":" not in tool_name:
                    for prefix in self.clients:
                        full_name = f"{prefix}:{tool_name}"
                        entry = self.tool_map.get(full_name)
                        if entry:
                            break

        if not entry:
            available = list(self.tool_map.keys())
            message = f"未知 MCP 工具: '{tool_name}'。可用: {available}"
            errors = self.discovery_errors()
            if errors:
                details = "; ".join(
                    f"{name}: {error}" for name, error in sorted(errors.items())
                )
                message += f"。服务器连接/发现失败: {details}"
            raise ValueError(message)

        server_name, tool_info = entry
        client = self.clients[server_name]

        try:
            # 防御：tool_info 可能缺 name（外部 MCP 服务数据不可信），
            # 用短名/全名做兜底，避免 KeyError 崩溃。
            target_name = tool_info.get(
                "name", tool_name.split(":")[-1] if ":" in tool_name else tool_name
            )
            result = client.call_tool(target_name, arguments)
        # broad-ok: annotate the failure, then re-raise to the caller
        except Exception:
            raise
        return result


    def close_all(self) -> None:
        """关闭所有连接。"""
        with self._lock:
            for name, client in self.clients.items():
                try:
                    client.close()
                # broad-ok: shutdown is best effort; clients are dropped either way
                except Exception as e:
                    logger.warning(f"关闭 MCP 服务器 '{name}' 失败: {e}")
            self.clients.clear()
            self.tool_map.clear()
            self._pending_configs.clear()
            self._short_name_owners.clear()
            self.ambiguous_short_names.clear()
            self.last_discovery_errors.clear()

    @classmethod
    def from_config(cls, servers_config: list[dict[str, Any]]) -> MCPRegistry:
        """从配置创建注册表。

        配置格式:
        [
            {"name": "filesystem", "command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "/path"]},
            {"name": "web", "url": "http://localhost:3000/sse"},
        ]
        """
        registry = cls()
        for server in servers_config:
            name = server.get("name", "unknown")
            try:
                registry.add_server(
                    name=name,
                    command=server.get("command"),
                    url=server.get("url"),
                    args=server.get("args"),
                    env=server.get("env"),
                    headers=server.get("headers"),
                )
            # broad-ok: adding a server reports failure, never raises mid-setup
            except Exception as e:
                logger.warning(f"添加 MCP 服务器 '{name}' 失败: {e}")
        return registry
