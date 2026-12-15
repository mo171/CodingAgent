# 03 · The Python in this repo

Only features this codebase really uses, each with its real line and the reason it was chosen. Your
environment runs Python 3.14.

---

## 1. Async: the foundation

### Why async at all
An agent spends nearly all its time **waiting**: for the model, a web page, a shell command. While
one `await` waits, the event loop can run something else. That is how several MCP servers connect
at the same time. It does **not** make CPU work faster.

### The five forms you must recognise

| Form | Example | Meaning |
|---|---|---|
| `async def` + `await` | [`agent/session.py:42`](../agent/session.py#L42) | A coroutine. Calling it does nothing until it is awaited. |
| `asyncio.run(...)` | [`main.py:345`](../main.py#L345) | Starts the event loop. Once, at the very top. |
| `async def` + `yield` | [`agent/agent.py:21`](../agent/agent.py#L21) | An **async generator**: hands out values one at a time, pausing between them. |
| `async for` | [`agent/agent.py:60`](../agent/agent.py#L60) | Consumes one. |
| `async with` | [`main.py:40`](../main.py#L40) | Runs async setup, and guarantees async cleanup. |

### Async generators cannot `yield from`
That is why [`agent/agent.py:28-29`](../agent/agent.py#L28-L29) re-yields by hand:
```python
async for event in self._agentic_loop():
    yield event
```
They also cannot `return value`. A bare `return` ends them ([`agent/agent.py:110`](../agent/agent.py#L110)). That is why the
loop reports its final text through an *event*, not a return value.

### Running things together: `gather` and `wait_for`
```python
# tools/mcp/mcp_manager.py:34-42
connection_tasks = [
    asyncio.wait_for(client.connect(), timeout=client.config.startup_timeout_sec)
    for name, client in self._clients.items()
]
await asyncio.gather(*connection_tasks, return_exceptions=True)
```
- `gather` runs them all at once, so ten servers take as long as the slowest one.
- `wait_for` cancels any one that takes too long.
- `return_exceptions=True` returns errors as values, so one broken server does not stop the others.
  Verified: a server with a nonsense command ended as `error` while the good one connected.

### Subprocesses without blocking
`asyncio.create_subprocess_exec` ([`tools/builtin/shell.py:96`](../tools/builtin/shell.py#L96)) and `create_subprocess_shell`
([`hooks/hook_system.py:44`](../hooks/hook_system.py#L44)). The first takes a list of arguments. The second takes one string and
lets the operating system's shell parse it. That difference causes a real Windows bug here (B21).

### The trap: blocking code inside `async def`
`DDGS().text(...)` at [`tools/builtin/web_search.py:26`](../tools/builtin/web_search.py#L26) and `console.input(...)` at [`main.py:48`](../main.py#L48) are
ordinary blocking calls. While they run, the entire event loop is frozen. The cure is
`await asyncio.to_thread(function, args)`.

---

## 2. Context managers

```python
# agent/agent.py:167-180
async def __aenter__(self) -> Agent:
    await self.session.initialize()
    return self
async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
    ...
    await self.session.client.close()
    await self.session.mcp_manager.shutdown()
```
`__aexit__` runs even when the body raises. Without it, an error could leave MCP server processes
running on your machine.

[`tools/mcp/client.py:70`](../tools/mcp/client.py#L70) calls `await self._client.__aenter__()` **by hand**. This is unusual but
deliberate: the connection must stay open between `connect()` and `disconnect()`, which are two
separate methods, so a normal `async with` block cannot span them.

---

## 3. Classes

### Abstract base class
`class Tool(abc.ABC)` with `@abc.abstractmethod async def execute` ([`tools/base.py:109-123`](../tools/base.py#L109-L123)).
Python refuses to create a tool that forgot `execute`, so mistakes appear at start-up, not in the
middle of a conversation.

### One attribute, three ways to provide it
This is the cleverest use of Python in the repo. `base.py` declares `name`, `description` and
`schema`. Each family of tools supplies them differently, and callers cannot tell:

| Tool family | How | Where |
|---|---|---|
| Built-in | class attribute: `name = "grep"` | [`tools/builtin/grep.py:22`](../tools/builtin/grep.py#L22) |
| Subagent | `@property` computed from its definition | [`tools/subagents.py:30-36`](../tools/subagents.py#L30-L36) |
| MCP | instance attribute set in `__init__`, and a `schema` property | [`tools/mcp/mcp_tool.py:20-30`](../tools/mcp/mcp_tool.py#L20-L30) |

`tool.name` works for all of them. This is **polymorphism**: the registry never asks what sort of
tool it has.

### `@classmethod` factories
`ToolResult.error_result(...)` and `ToolResult.success_result(...)` ([`tools/base.py:66-82`](../tools/base.py#L66-L82)). They
name the intent, and they make it impossible to build a "successful" result that has an error.

### Properties with setters, and a bug to learn from
```python
# config/config.py:144-150
@property
def temperature(self) -> float:
    return self.model.temperature

@model_name.setter              # ← should be @temperature.setter
def temperature(self, value):
    self.model.temperature = value
```
`@x.setter` means "copy property `x`, replace its setter". Here it copies **`model_name`**, so the
result has `model_name`'s getter. Verified: `config.temperature` returns `'fake/model'`. A
one-word mistake, and Python has no reason to complain (B14).

### Operator overloading
`TokenUsage.__add__` ([`client/response.py:33`](../client/response.py#L33)) is what makes `self.total_usage += usage` work at
[`context/manager.py:122`](../context/manager.py#L122). With no `__iadd__`, Python falls back to `a = a + b`.

---

## 4. Dataclass or Pydantic? The repo uses both on purpose

| | `@dataclass` | Pydantic `BaseModel` |
|---|---|---|
| Checks types at run time | no | **yes** |
| Converts `"5"` to `5` | no | yes |
| Can describe itself as JSON Schema | no | **yes** |
| Use it for | data your own code creates | data from **outside**: the model, a TOML file |
| Examples | `ToolResult`, `MessageItem`, `ApprovalContext` | `EditParams`, `Config`, `HookConfig` |

**The rule to say in an interview:** *"Pydantic at the borders, dataclasses inside."*

### Pydantic features used here
- `Field(..., description=...)`: `...` means required. The description is **read by the model**.
- `Field(120, ge=1, le=600)` ([`tools/builtin/shell.py:33`](../tools/builtin/shell.py#L33)): default plus limits.
- `default_factory=lambda: os.environ.get("MODEL") or DEFAULT_MODEL` ([`config/config.py:18`](../config/config.py#L18)): worked
  out each time an object is created, not once when the file is imported.
- `@model_validator(mode="after")` ([`config/config.py:44`](../config/config.py#L44)): checks that involve several fields, such
  as "an MCP server has a command or a URL, not both".
- `model_json_schema(...)` ([`tools/base.py:168`](../tools/base.py#L168)): writes the schema the model receives.
- `model_dump(mode="json")` ([`config/config.py:164`](../config/config.py#L164)): turns paths and enums into plain values. The
  subagent uses it to copy the config.

### `field(default_factory=dict)`
`metadata: dict = field(default_factory=dict)` ([`tools/base.py:60`](../tools/base.py#L60)). A plain `= {}` would be shared
by every instance, so dataclasses refuse it.

---

## 5. Enums that are also strings

`class ApprovalPolicy(str, Enum)` ([`config/config.py:62`](../config/config.py#L62)). Because each member *is* a string:
- TOML text like `"on-request"` converts straight into a member.
- `ApprovalPolicy("yolo")` looks one up by value ([`main.py:155`](../main.py#L155)).
- It can be written to JSON.

The weakness: the value is just text, so nobody notices a typo. `AUTO_EDIT = "auto-edut"`
([`config/config.py:66`](../config/config.py#L66)) means a correct `approval = "auto-edit"` is **rejected** as invalid (B28).

---

## 6. Loading code while running

[`tools/discovery.py:17-28`](../tools/discovery.py#L17-L28) imports a file by path:
```python
spec = importlib.util.spec_from_file_location(module_name, file_path)  # the plan
module = importlib.util.module_from_spec(spec)                         # an empty module
sys.modules[module_name] = module                                      # make it findable
spec.loader.exec_module(module)                                        # run the file's code
```
Then [`tools/discovery.py:33-41`](../tools/discovery.py#L33-L41) looks inside for classes that are subclasses of `Tool`. The check
`obj.__module__ == module.__name__` keeps only classes **defined** in that file, not ones it merely
imported. This is how plugin systems work.

### Packages without `__init__.py`
`agent/`, `config/`, `tools/` and others have none. Python still imports them, as **namespace
packages**. The catch: if any *regular* package with the same name is installed, it wins, even
though your folder comes first on the path. That is exactly why your app does not start today (B1).
Adding an empty `config/__init__.py` fixes it. Verified.

---

## 7. Smaller idioms worth naming

| Idiom | Where | What it does |
|---|---|---|
| `*([x, ""] if x else [])` | [`main.py:33`](../main.py#L33) | Adds items to a list only if there is something to add |
| `deque(maxlen=20)` | [`context/loop_detector.py:9`](../context/loop_detector.py#L9) | A list that forgets its oldest item by itself |
| `recent[:n] == recent[n:]` | [`context/loop_detector.py:43`](../context/loop_detector.py#L43) | Are the two halves equal? That is a cycle |
| `dirs[:] = [...]` | [`tools/builtin/grep.py:101`](../tools/builtin/grep.py#L101) | Changes the list **in place**, so `os.walk` skips those folders. `dirs = [...]` would do nothing |
| `key=lambda p: (not p.is_dir(), p.name.lower())` | [`tools/builtin/list_dir.py:33`](../tools/builtin/list_dir.py#L33) | Folders first, because `False` sorts before `True` |
| `raise X(...) from e` | [`config/loader.py:44`](../config/loader.py#L44) | Keeps the original error attached |
| `fnmatch(k.upper(), pattern.upper())` | [`tools/builtin/shell.py:151`](../tools/builtin/shell.py#L151) | Wildcard match, ignoring case |
| `{"a", b}` against `{"a": b}` | [`tools/registry.py:137-140`](../tools/registry.py#L137-L140) | A comma where a colon belongs makes a **set**, not a dictionary. A real slip (B34) |
| f-string without the `f` | [`config/loader.py:44`](../config/loader.py#L44) | Prints the braces literally. Also real (B29) |
| binary search on length | [`utils/text.py:72-77`](../utils/text.py#L72-L77) | Finds the longest text that fits a token budget in few steps |
| `any` as a type | [`context/manager.py:72`](../context/manager.py#L72) | Should be `Any`. Lowercase `any` is a function. Harmless at run time, wrong to a type checker |

---

## 8. Type hints you should be able to read aloud

| Hint | Reads as |
|---|---|
| `Callable[[ToolConfirmation], bool] \| None` ([`agent/agent.py:15`](../agent/agent.py#L15)) | A function taking a confirmation and returning true or false, or nothing |
| `AsyncGenerator[AgentEvent, None]` ([`agent/agent.py:37`](../agent/agent.py#L37)) | Yields events; nothing can be sent into it |
| `dict[str, Any] \| type["BaseModel"]` ([`tools/base.py:118`](../tools/base.py#L118)) | A dictionary, or a Pydantic **class**, not an instance |
| `tuple[str \| None, TokenUsage \| None]` ([`context/compaction.py:59`](../context/compaction.py#L59)) | A pair, where either may be missing |

`from __future__ import annotations` ([`agent/agent.py:1`](../agent/agent.py#L1)) lets a class mention itself in its own
hints, such as `-> Agent` inside `Agent`.

## Recall check
1. Why does `gather` use `return_exceptions=True` for MCP?
2. Why is `ToolResult` a dataclass but `EditParams` a Pydantic model?
3. Why does `dirs[:] = …` work when `dirs = …` does not?
4. What does `@model_name.setter` do when placed above `temperature`?
5. Which two calls in this repo block the event loop?

<details><summary>Answers</summary>

1. So one failing server does not cancel the others.
2. The result is created by our code. The params come from the model, so they need checking and a schema.
3. `os.walk` holds the same list object. Slice assignment edits it; plain assignment only renames.
4. Builds a property with `model_name`'s getter, so reading `temperature` returns the model name.
5. `DDGS().text` in `web_search.py` and `console.input` in `main.py`.
</details>
