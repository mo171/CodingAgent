# 10 · MCP, the Model Context Protocol

**You will learn:** what MCP is for, how its pieces talk, what changed in 2026, and how three small files
connect it to this agent.

---

## Part 1: The idea

### The problem
Suppose there are 5 agents and 20 services (GitHub, a database, Slack…). Without a standard, someone writes
5 × 20 = 100 connectors. With a shared protocol, each agent speaks it once and each service speaks it once:
5 + 20 = 25. People compare MCP to USB-C: one plug for everything.

Anthropic published it as an open standard in November 2024, and it is now supported across the industry.

### Three roles

| Role | What it is | Here |
|---|---|---|
| **Host** | The application with the model | This agent |
| **Client** | One connection to one server, inside the host | `MCPClient` |
| **Server** | A program offering abilities | `npx …server-filesystem`, or your own |

### What a server can offer

| | Who decides to use it | Example | Used here |
|---|---|---|---|
| **Tools** | the model | `create_issue` | ✅ |
| **Resources** | the application | a file or a table to read | ❌ |
| **Prompts** | the person | a ready-made template | ❌ |

### How they talk
Messages are **JSON-RPC 2.0**: small JSON requests with a method such as `tools/list` or `tools/call`.
They travel over a **transport**:

| Transport | How | Use it for |
|---|---|---|
| **stdio** | The host starts the server as a child process and uses its input and output | Local tools |
| **Streamable HTTP** | Ordinary web requests | Remote servers |
| **HTTP + SSE** | The older web transport, replaced in March 2025 and now deprecated | Old servers only |

### What changed in 2026
The revision dated 28 July 2026 made the protocol **stateless**: the opening `initialize` handshake and
protocol-level sessions were removed, and each request carries what it needs. That makes servers easier to
run behind a load balancer. Reports differ on details, so check the official changelog before quoting
specifics. In this repo the `fastmcp` library hides all of it.

---

## Part 2: How this repo does it

### Why three files

| File | Responsibility | In one word |
|---|---|---|
| `tools/mcp/client.py` | One connection: start, list tools, call, stop | **Connect** |
| `tools/mcp/mcp_manager.py` | All connections, and giving their tools to the registry | **Manage** |
| `tools/mcp/mcp_tool.py` | Makes a remote tool look like a local `Tool` | **Adapt** |

The last one is the **Adapter pattern**, and it is why the agent loop contains no mention of MCP at all.

### Start-up
1. `Session.initialize` calls `mcp_manager.initialize()` ([`agent/session.py:42`](../agent/session.py#L42)).
2. The manager makes an `MCPClient` for each enabled server in the config ([`tools/mcp/mcp_manager.py:27-35`](../tools/mcp/mcp_manager.py#L27-L35)).
3. All connect **at the same time**, each with its own time limit, 10 seconds by default. A failure is
   logged as a warning and recorded, not raised ([`tools/mcp/mcp_manager.py:37-45`](../tools/mcp/mcp_manager.py#L37-L45)).
4. Each client picks its transport ([`tools/mcp/client.py:50-73`](../tools/mcp/client.py#L50-L73)), connects, and asks for the tool list.
5. `register_tools` wraps every tool and adds it to the registry ([`tools/mcp/mcp_manager.py:59-76`](../tools/mcp/mcp_manager.py#L59-L76)).

### Names
A remote tool is registered as `<server>__<tool>`, such as `filesystem__read_file`
([`tools/mcp/mcp_manager.py:71`](../tools/mcp/mcp_manager.py#L71)). Two servers may both have `search`, and the prefix keeps them apart.
Inside, the original name is kept for the real call ([`tools/mcp/mcp_tool.py:44`](../tools/mcp/mcp_tool.py#L44)).

### Schemas
The server supplies a JSON schema, so `MCPTool.schema` returns a **dictionary**, not a Pydantic class. That
is the reason `to_openai_schema` in `base.py` has a second branch.

It passes on `properties`, `required` and, for nested types, `$defs` ([`tools/mcp/mcp_tool.py:23`](../tools/mcp/mcp_tool.py#L23)).

### A call
```
model asks for demo__add {"a": 2, "b": 3}
  → registry.invoke        (the same path as any tool)
  → MCPTool.execute        tools/mcp/mcp_tool.py:37
  → MCPClient.call_tool    tools/mcp/client.py:96     original name: "add"
  → fastmcp → server process
  ← content items → joined as text → ToolResult
```
Verified with a real server: the model received `5`.

### Shut-down
Leaving `async with Agent` calls `mcp_manager.shutdown()`, which disconnects all. Without it, server
processes would stay alive after the program ends.

### Configuration
```toml
[mcp_servers.filesystem]
command = "npx"
args = ["-y", "@modelcontextprotocol/server-filesystem", "C:/path/to/project"]
startup_timeout_sec = 30        # npx may need to download first

[mcp_servers.remote]
url = "http://localhost:8000/mcp"    # a URL ending in /sse uses the older transport
# transport = "sse"                  # or say it yourself: "http" or "sse"
```
Give `command` **or** `url`, never both. A validator enforces it ([`config/config.py:65-80`](../config/config.py#L65-L80)).
Check the result with `/mcp`.

---

## Part 3: Weak points

1. **No permission question.** MCP tools count as mutating, yet nothing makes the approval manager ask. Any
   tool on any server runs at once. Recipe in [13](13-safety-and-approval.md).
2. **The server inherits your environment**, so it may use variables such as `GITHUB_TOKEN`. An exported
   `API_KEY`, the key for the language model, is removed ([`tools/mcp/client.py:57`](../tools/mcp/client.py#L57)).
3. **No reconnection** if a server dies during a session.
4. **Your `config.toml`** points at another person's Mac folders. Those servers cannot work on this PC.

### Fixed on 15 Dec 2026
- Modern HTTP servers could not connect, because every URL used the old SSE transport (B38).
- The reason for a failed connection was never shown.
- `/stats` counted MCP *tools* and called them servers (B33).
- The MCP library renamed `inputSchema` to `input_schema`. Both names now work
  ([`tools/mcp/client.py:93`](../tools/mcp/client.py#L93)). If this had gone unnoticed, tools would one day have silently lost their
  parameters.

### The security view
A server's tool *descriptions* go straight into your model's context. A hostile server can hide
instructions there. This is called **tool poisoning**. Only connect servers you trust, treat their output as
untrusted data, and ask before they act.

---

## Part 4: Change it yourself

### Build a server in ten lines (tested)
```python
from fastmcp import FastMCP

mcp = FastMCP("demo")

@mcp.tool
def add(a: int, b: int) -> int:
    "Add two numbers"
    return a + b

mcp.run()
```
The type hints become the schema, and the docstring becomes the description: the same idea as Pydantic in
this repo.
```toml
[mcp_servers.demo]
command = "python"
args = ["C:/path/to/server.py"]
```
Restart, and the model has `demo__add`.

### Other changes

| I want to… | Where |
|---|---|
| Turn a server off | `enabled = false` |
| Show the reason in `/mcp` as well | Keep the exception on the client in `MCPManager.initialize`, and include it in `get_all_servers` |
| Offer only some of a server's tools | Filter in `register_tools`, or use `allowed_tools` with full names such as `demo__add` |
| Pass a token to a server | `env = { GITHUB_TOKEN = "…" }` under the server. `config.toml` is ignored by git |
| Hide your secrets from servers | Build `env` from a short safe list at [`tools/mcp/client.py:54`](../tools/mcp/client.py#L54) |

---

## Part 5: Interview questions

**MCP or plain function calling?** They are different layers. Function calling is how a *model* asks for a
tool. MCP is how a *program* finds and runs tools in another process. This repo turns MCP tools into
function-calling tools.

**When would you not use MCP?** When only your own program needs the tool. An in-process class is simpler
and faster.

**What happens if a server crashes during a session?** The call raises, `MCPTool.execute` catches it and
returns `MCP tool failed: …`. The model is told. There is no reconnection.

**Why prefix the names?** To avoid collisions, and so that the model and the person can see where a tool
comes from.

**How do you keep 100 MCP tools from flooding the context?** Expose a subset per task, or let the model
search for tools and load only what it needs.

## Recall check
1. Host, client, server: which is which here?
2. What does each of the three files do, in one word?
3. Why can `schema` be a dictionary?
4. How is the transport chosen for a URL?

<details><summary>Answers</summary>

1. The agent is the host, `MCPClient` is a client, the launched program is the server.
2. Connect, manage, adapt.
3. Servers already provide JSON schemas.
4. `transport`, if set. Otherwise SSE for a URL ending in `/sse`, and Streamable HTTP for the rest.
</details>

**Sources:** [MCP transports](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports) ·
[MCP blog, 28 July 2026 revision](https://blog.modelcontextprotocol.io/posts/2026-07-28/) ·
[FastMCP transports](https://gofastmcp.com/clients/transports)
