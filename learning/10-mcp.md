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
1. `Session.initialize` calls `mcp_manager.initialize()` ([`agent/session.py:43`](../agent/session.py#L43)).
2. The manager makes an `MCPClient` for each enabled server in the config ([`tools/mcp/mcp_manager.py:24-32`](../tools/mcp/mcp_manager.py#L24-L32)).
3. All connect **at the same time**, each with its own time limit, 10 seconds by default. A failure is
   recorded, not raised ([`tools/mcp/mcp_manager.py:34-42`](../tools/mcp/mcp_manager.py#L34-L42)).
4. Each client picks its transport ([`tools/mcp/client.py:46-59`](../tools/mcp/client.py#L46-L59)), connects, and asks for the tool list.
5. `register_tools` wraps every tool and adds it to the registry ([`tools/mcp/mcp_manager.py:46-63`](../tools/mcp/mcp_manager.py#L46-L63)).

### Names
A remote tool is registered as `<server>__<tool>`, such as `filesystem__read_file`
([`tools/mcp/mcp_manager.py:58`](../tools/mcp/mcp_manager.py#L58)). Two servers may both have `search`, and the prefix keeps them apart.
Inside, the original name is kept for the real call ([`tools/mcp/mcp_tool.py:40`](../tools/mcp/mcp_tool.py#L40)).

### Schemas
The server supplies a JSON schema, so `MCPTool.schema` returns a **dictionary**, not a Pydantic class. That
is the reason `to_openai_schema` in `base.py` has a second branch.

It passes on only `properties` and `required` ([`tools/mcp/mcp_tool.py:24-30`](../tools/mcp/mcp_tool.py#L24-L30)). A schema that uses `$defs`
for nested types would lose its definitions.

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
url = "http://localhost:8000/sse"
```
Give `command` **or** `url`, never both. A validator enforces it ([`config/config.py:44-59`](../config/config.py#L44-L59)).
Check the result with `/mcp`.

---

## Part 3: Weak points

1. **Modern HTTP servers do not connect (B38).** Any `url` uses the old SSE transport
   ([`tools/mcp/client.py:59`](../tools/mcp/client.py#L59)). Verified: a current FastMCP HTTP server ended with status `error`. The fix
   below connected.
2. **Errors are silent.** A failed server shows `error` in `/mcp`, but the reason is never printed.
3. **No permission question.** MCP tools count as mutating, yet nothing makes the approval manager ask. Any
   tool on any server runs at once. Recipe in [13](13-safety-and-approval.md).
4. **The server sees all your environment variables**, including `API_KEY`: `os.environ.copy()` at
   [`tools/mcp/client.py:48`](../tools/mcp/client.py#L48). The shell tool removes secrets, but this does not.
5. **`/stats` is wrong:** `mcp_servers` counts *tools*, not servers (B33).
6. **A renamed field:** the installed library warns that `inputSchema` is now `input_schema`
   ([`tools/mcp/client.py:78`](../tools/mcp/client.py#L78)). The `hasattr` check means that when the old name disappears, tools would
   silently lose their parameters.
7. **Your `config.toml`** points at another person's Mac folders. Those servers cannot work on this PC.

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

### Support modern HTTP servers (tested)
In `tools/mcp/client.py`, import `StreamableHttpTransport` from `fastmcp.client.transports`, and end
`_create_transport` with:
```python
if self.config.url.rstrip("/").endswith("/sse"):
    return SSETransport(url=self.config.url)
return StreamableHttpTransport(url=self.config.url)
```

### Other changes

| I want to… | Where |
|---|---|
| Turn a server off | `enabled = false` |
| Show why a server failed | Keep the exception in `MCPClient.connect` and include it in `get_all_servers` |
| Offer only some of a server's tools | Filter in `register_tools`, or use `allowed_tools` with full names such as `demo__add` |
| Pass a token to a server | `env = { GITHUB_TOKEN = "…" }` under the server. `config.toml` is ignored by git |
| Hide your secrets from servers | Build `env` from a short safe list at [`tools/mcp/client.py:48`](../tools/mcp/client.py#L48) |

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
4. Which transport is missing?

<details><summary>Answers</summary>

1. The agent is the host, `MCPClient` is a client, the launched program is the server.
2. Connect, manage, adapt.
3. Servers already provide JSON schemas.
4. Streamable HTTP.
</details>

**Sources:** [MCP transports](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports) ·
[MCP blog, 28 July 2026 revision](https://blog.modelcontextprotocol.io/posts/2026-07-28/) ·
[FastMCP transports](https://gofastmcp.com/clients/transports)
