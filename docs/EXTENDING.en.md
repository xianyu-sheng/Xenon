# Extending Xenon

> English | [中文版](EXTENDING.md)
>
> *Note: This translation may lag behind the source documentation; the [Chinese version](EXTENDING.md) is the authoritative source of truth. (Synchronized with commit `730d198`).*

Xenon provides five registry-based extension paths without requiring modifications to the core codebase.

## 1. Registering MCP Servers (Terminal Commands)

```bash
# Filesystem MCP server
xenon> /mcp add fs npx -y @modelcontextprotocol/server-filesystem .
✅ MCP server 'fs' connected. 10 tools discovered.

# Remote MCP server (HTTP+SSE, 2024-11-05: GET the stream for the endpoint event first)
xenon> /mcp add web http://localhost:3000/sse

# List connected servers
xenon> /mcp list
```

The URL above must be a HTTP+SSE MCP server (2024-11-05): the client opens a `GET` stream, waits for the `event: endpoint` announcement, then `POST`s JSON-RPC requests to that session endpoint and correlates responses by JSON-RPC `id` on the stream. Responses returned inline by a `POST` are also accepted, but the `endpoint` handshake is required. Streamable HTTP (2025-03-26) is not implemented, so do not point this at a Streamable HTTP-only endpoint. `/mcp list` reports `sse: 已握手 endpoint=…` or the failure reason. For details on configuration versus connection validation, see [MCP Transport Boundaries](reference/INTEGRATIONS.md#mcp-传输边界).

`/mcp add` checks the target server's actual handshake and tool discovery: initialization failures (for example, `POST` returning 405/503) are reported as a connection failure with the reason instead of "connected, 0 tools discovered"; an empty `tools/list` array is still a successful connection. Config persistence alone only means the config was saved, not that the handshake succeeded.

Source: `xenon/repl/command_groups/resources.py`, `xenon/mcp/registry.py`

## 2. Registering Agent Skills (Terminal Commands)

```bash
# Interactive creation
xenon> /skill create

# Import from GitHub
xenon> /skill import https://github.com/user/repo/tree/main/skills/my-skill

# List installed skills
xenon> /skill list
```

Skills are stored in `.xenon/skills/<name>/SKILL.md` and are loaded automatically upon startup.  
Source: `xenon/repl/skill_manager.py`

## 3. Registering Tool Handlers (Python API)

```python
from xenon.nodes.tool_registry import register_tool_handler


def my_search_handler(node, context):
    query = getattr(node, "search_pattern", "")
    # Execute search logic
    return {
        "action_type": "my_search",
        "success": True,
        "content": f"Search results: {query}",
    }


register_tool_handler(
    "my_search",
    my_search_handler,
    description="Search my knowledge base",
)
```

Once registered, the tool automatically appears in the tool list visible to the model.  
Source: `xenon/nodes/tool_registry.py`

## 4. Adding a Mode / Loop Profile (Python API)

Engine classes are gone: there is one `LoopRuntime`, and a mode is just a **phase-parameter
table** for it. Add a `ModeSpec` in `xenon/modes.py` and `/mode`, the setup wizard,
`--mode` and the router all pick it up:

```python
from xenon.kernel.strategies import LoopProfile
from xenon.modes import MODE_CATALOG, ModeSpec

MODE_CATALOG["review-only"] = ModeSpec(
    name="review-only",
    description="Read-only review: plan first, then execute step by step",
    loop=LoopProfile(plan=True, step_scope=True, step_calls=4),
)
```

- `loop` declares which phases run (plan / step / reflect) and the per-step budget;
- a mode with `loop=None` is refused by the kernel (fail closed);
- when a name is only an alias, set `alias_of` instead of copying the parameters
  (`react` points at `direct` for exactly this reason);
- "add another executor" is *not* an extension point — that would fork the single loop
  back into multiple engines.

Source: `xenon/modes.py` (`MODE_CATALOG`), `xenon/kernel/strategies/__init__.py` (`LoopProfile`)

## 5. Registering Terminal Commands (Python API)

```python
from xenon.repl.command_registry import command_handler, register_command

register_command(
    "/myfeature",
    "My new feature",
    "/myfeature [args] - Do something",
)


@command_handler("/myfeature")
def _cmd_myfeature(*, args: str, session_state: dict, **kwargs):
    # Command logic
    return f"Processing complete: {args}"
```

After restarting, `/help` will automatically list the new command.  
Source: `xenon/repl/command_registry.py`
