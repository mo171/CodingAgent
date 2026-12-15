# 03 · Python & Advanced Syntax, Taught From Your Code

Every section: **the code from your repo → what it means → the gotcha → a quick self-test.**
Ordered from foundations to advanced. Your venv runs **Python 3.14.7**.

---

## Part 1: Type hints

### 1.1 Basic annotations and `X | None`
```python
# main.py:15
self.agent : Agent | None = None
# client/llm_client.py:9
self._client : AsyncOpenAI | None = None
# agent/agent.py:18
final_response: str | None = None
```
- `X | None` (PEP 604, Python 3.10+) means "an X or `None`". It's the same as `Optional[X]`.
- Annotations are **not enforced at runtime**. Python happily stores the wrong type. They're for
  readers, IDEs and type checkers (mypy, pyright).
- **Gotcha from your code (now fixed):** `add_assistant_message(self, content: str)` was called
  with `response_text or None`. A type checker would flag that; Python didn't care. The signature
  is now `content: str | None`.

### 1.2 Generic collection types
```python
# client/llm_client.py:27
messages: list[dict[str, Any]]
# tools/base.py:24
metadata: dict[str, Any] = field(default_factory=dict)
# ui/tui.py:99
def _ordered_args(self, tool_name: str, args: dict[str, Any]) -> list[tuple]:
```
- Built-in generics (`list[int]`, `dict[str, Any]`) work since 3.9. You don't need `typing.List`.
- `Any` means "I'm not checking this". It's the escape hatch.
- `tuple[int, str] | None` ([ui/tui.py:188](https://github.com/mo171/CodingAgent/blob/9190ba2/ui/tui.py#L188)) means "a 2-tuple, or None".

### 1.3 `AsyncGenerator[YieldType, SendType]`
```python
# agent/agent.py:28
async def _agentic_loop(self, message: str) -> AsyncGenerator[AgentEvent, None]:
```
- The first parameter is what the generator **yields**, the second is what you can `.asend()` into it
  (here nothing, so `None`). Non-async equivalent: `Generator[Yield, Send, Return]`.
- `Agent.run` has no return annotation at all, but it's also an async generator (it contains
  `yield`).

### 1.4 `type[...]` and string annotations
```python
# tools/base.py:74
def schema(self) -> dict[str, Any] | type["BaseModel"]:
```
- `type[BaseModel]` means "the class BaseModel or a subclass", **not an instance**. That's
  exactly right: `ReadFileTool.schema` is the class `ReadFileParams`, not `ReadFileParams(...)`.
- `"BaseModel"` in quotes is a forward-reference string (not needed here since it's imported,
  but harmless).

### 1.5 `from __future__ import annotations` (PEP 563) vs lazy annotations (PEP 649)
```python
# agent/agent.py:1, agent/events.py:1, client/response.py:1, tools/base.py:1
from __future__ import annotations
...
class AgentEvent:
    @classmethod
    def agent_start(cls, message: str) -> AgentEvent:   # AgentEvent isn't fully defined yet!
```
- Without it (on Python ≤3.13), `-> AgentEvent` inside the class body raises `NameError`, because
  the name `AgentEvent` doesn't exist until the class statement finishes.
- With it, **all annotations are stored as strings** and never evaluated, so forward references
  just work.
- **Python 3.14 (your venv)** made annotations lazy by default (PEP 649). That's why
  [prompts/system.py:7](https://github.com/mo171/CodingAgent/blob/9190ba2/prompts/system.py#L7) can say `config: Config` even though the
  `Config` import is commented out: the file imports fine, and only *inspecting*
  `__annotations__` raises `NameError` (verified). On 3.12 this file would crash on import.
  **This is a great interview detail.**

> Self-test: in `client/response.py`, which annotation needs the future import? → `other: TokenUsage`
> inside `TokenUsage.__add__` (line 25) refers to the class being defined.

---

## Part 2: Dataclasses

### 2.1 `@dataclass` generates the boilerplate
```python
# client/response.py:18-23
@dataclass
class TokenUsage:
      prompt_tokens: int = 0
      completion_tokens: int = 0
      total_tokens: int = 0
      cached_tokens: int = 0
```
The decorator reads the **annotated class attributes** and generates:
- `__init__(self, prompt_tokens=0, completion_tokens=0, ...)`
- `__repr__`: `TokenUsage(prompt_tokens=5, ...)`
- `__eq__`: compares field by field. That's why the test can do
  `assertEqual(events[-1].usage, TokenUsage(prompt_tokens=5, completion_tokens=2, total_tokens=7))`.

**Rule:** fields without defaults must come before fields with defaults. Look at `StreamEvent`:
`type` (no default) first, then the optional ones (`= None`).

### 2.2 `field(default_factory=...)`: the mutable default trap
```python
# agent/events.py:20
data: dict[str, Any] = field(default_factory=dict)
# tools/base.py:24
metadata: dict[str, Any] = field(default_factory=dict)
```
- Writing `data: dict = {}` is **rejected** by dataclasses (`ValueError: mutable default`),
  because one dict would be shared by every instance.
- `default_factory=dict` calls `dict()` fresh **per instance**.
- The plain-function version of the same trap is `def f(x=[])`: the list is created once at
  definition time and shared across calls.

### 2.3 Methods on dataclasses, and `__dict__`
```python
# context/manager.py:15-21
def to_dict(self) -> dict[str, Any]:
    result: dict[str, Any] = {"role": self.role}
    if self.content:
        result['content'] = self.content
    return result
# agent/events.py:37
"usage": usage.__dict__ if usage else None
```
- Dataclasses are normal classes, so you can add methods.
- `obj.__dict__` is the instance attribute dictionary. For a plain dataclass it equals
  `dataclasses.asdict(obj)` for flat fields (`asdict` also recurses into nested dataclasses).

---

## Part 3: Enums

### 3.1 `class X(str, Enum)`: string-valued enums
```python
# agent/events.py:9-15
class AgentEventType(str, Enum):
    AGENT_START  = "agent_start"
    ...
```
- Multiple inheritance: each member **is a `str`** *and* an `Enum`.
- So `AgentEventType.AGENT_START == "agent_start"` is `True`, and `json.dumps` writes it as a string.
- Compare with `is` or `==`: members are singletons.
- Python 3.11+ also has `enum.StrEnum`, the modern equivalent.

### 3.2 The trailing-comma accident
```python
# tools/base.py:11-16
READ="read",       # ← trailing comma: the value is the tuple ("read",)
...
MCP = "mcp"        # ← no comma
```
- `x = "read",` creates a **tuple** in Python. Anywhere else this would be a bug.
- It *happens* to work here: for mixed-in enums, a tuple value is unpacked into the mixin's
  constructor, so `str("read")` gives `"read"` (verified: `ToolKind.READ.value == 'read'`).
- Remove the commas anyway, because it confuses readers.

---

## Part 4: Classes, methods and dunders

### 4.1 `@classmethod` factories (named constructors)
```python
# agent/events.py:51-58
@classmethod
def text_delta(cls, content: str) -> AgentEvent:
    return cls(type=AgentEventType.TEXT_DELTA, data={"content": content})
```
- `cls` is the class itself (not an instance). `cls(...)` calls the constructor.
- Why `cls` instead of hardcoding `AgentEvent(...)`? Subclasses calling `.text_delta` get an
  instance of **the subclass**.
- Same pattern in `ToolResult.error_result` / `success_result` ([tools/base.py:27-50](https://github.com/mo171/CodingAgent/blob/9190ba2/tools/base.py#L27-L50)).
- `@staticmethod` would receive neither `self` nor `cls`.

### 4.2 `**kwargs` forwarding
```python
# tools/base.py:39-50
def success_result(cls, output: str = "", **kwargs: Any):
    return cls(success=True, output=output, error=None, **kwargs)
```
- In a signature, `**kwargs` **collects** extra keyword args into a dict.
- In a call, `**kwargs` **spreads** a dict back into keyword args.
- Gotcha from your code: `read_file.py` passes `truncated=truncated`. Before `ToolResult` got a
  `truncated` field (fixed 8 Dec 2026), that raised `TypeError: unexpected keyword argument
  'truncated'` (verified). Forwarding is only as safe as the target's signature.

```python
# client/llm_client.py:78: spreading a dict into a call
response = await client.chat.completions.create(**kwargs)
# tools/builtin/read_file.py:43: dict → pydantic model
params = ReadFileParams(**invocation.params)
# ui/tui.py:516-518: *args spreading a list
Panel(Group(*blocks), ...)
```

### 4.3 Dunder (magic) methods in the repo
| Dunder | Where | Makes this work |
|---|---|---|
| `__init__` | everywhere | construction |
| `__str__` | [client/response.py:9](https://github.com/mo171/CodingAgent/blob/9190ba2/client/response.py#L9) | `str(delta)` / `print(delta)` gives the content |
| `__add__` | [client/response.py:25](https://github.com/mo171/CodingAgent/blob/9190ba2/client/response.py#L25) | `usage_a + usage_b` (operator overloading) |
| `__aenter__` / `__aexit__` | [agent/agent.py:49-55](https://github.com/mo171/CodingAgent/blob/9190ba2/agent/agent.py#L49-L55) | `async with Agent() as agent:` |
| `__aiter__` | [tests/test_llm_client.py:10](https://github.com/mo171/CodingAgent/blob/9190ba2/tests/test_llm_client.py#L10) | `async for x in FakeStream()` |
| `__eq__`, `__repr__` | auto-generated by `@dataclass` | equality checks in tests, readable debugging |
| `__dict__` | [agent/events.py:37](https://github.com/mo171/CodingAgent/blob/9190ba2/agent/events.py#L37) | attribute dict of an instance |

Interview line: *"`__add__` on `TokenUsage` lets me sum usage across turns of an agent loop
with `sum(usages, TokenUsage())`."* (`sum` starts from its second argument and uses `+`.)
(This failed until the `totaal_tokens` typo was fixed on 8 Dec 2026.)

### 4.4 `@property`, and overriding it with a class attribute
```python
# tools/base.py:73-75
@property
def schema(self) -> dict[str, Any] | type["BaseModel"]:
    raise NotImplementedError("Tool must define schemas property")
# tools/builtin/read_file.py:37
schema = ReadFileParams
```
- A property is a computed attribute: `tool.schema` (no parentheses) runs the method.
- A subclass can replace it with a **plain class attribute** of the same name. Attribute lookup
  finds `ReadFileTool.schema` first in the MRO (method resolution order), so the base property is
  never reached (verified).
- Subclasses could also define their own `@property def schema` if they needed logic.

### 4.5 Abstract base classes (`abc`)
```python
# tools/base.py:65, 77-79
class Tool(abc.ABC):
    @abc.abstractmethod
    async def execute(self, invocation: ToolInvocation) -> ToolResult:
        pass
```
- You can't instantiate a class that still has abstract methods:
  `Tool()` → `TypeError: Can't instantiate abstract class Tool without an implementation for abstract method 'execute'` (verified).
- This **enforces the contract**: every tool must implement `execute`.
- `schema` is *not* abstract (it raises at runtime instead), so a tool that forgets it can be
  created and fails later. A design choice worth discussing.

### 4.6 Class attributes as configuration
```python
# tools/builtin/read_file.py:29-40
name = "read_file"
kind = ToolKind.READ
MAX_FILE_SIZE = 1024 * 1024 * 10
MAX_OUTPUT_TOKENS = 25000
```
- Defined on the class and shared by all instances. Read them with `self.MAX_FILE_SIZE`: lookup
  falls back from the instance to the class.
- UPPER_CASE is a naming convention meaning "constant".

### 4.7 Duck typing with `getattr` / `hasattr`
```python
# ui/tui.py:69-70
self.cwd = getattr(config, "cwd", Path.cwd()) if config else Path.cwd()
self.model_name = getattr(config, "model_name", "agent")
# client/llm_client.py:84
if hasattr(chunk, "usage") and chunk.usage:
```
- `getattr(obj, "name", default)` means "use the attribute if it exists, else the default".
- "If it walks like a duck…": the TUI works with *any* config-like object.
- Gotcha: the default `Path.cwd()` is evaluated **even when the attribute exists** (arguments are
  always evaluated before the call).

---

## Part 5: async / await (the heart of this project)

### 5.1 Why async here?
LLM calls are **I/O-bound**: you wait hundreds of milliseconds to seconds for the network. With
`async`, while one coroutine waits on the socket, the event loop can run other work (in the
future: parallel tool calls, a spinner, multiple sub-agents).

### 5.2 Coroutines, `await` and `asyncio.run`
```python
# main.py:60
result = asyncio.run(cli.run_single(prompt))
# client/llm_client.py:52
await asyncio.sleep(wait_time)
```
- `async def f()` defines a coroutine function. Calling `f()` **doesn't run it**: it returns a
  coroutine object.
- `await` runs it and suspends the current coroutine until it finishes.
- `asyncio.run(coro)` creates an event loop, runs `coro` to completion, then closes the loop.
  It's the bridge from sync code (Click's `main`) to async code. Call it once, at the top.
- **Never** use `time.sleep` in async code: it blocks the whole loop. `asyncio.sleep` yields
  control.

### 5.3 Async generators (`async def` + `yield`)
```python
# agent/agent.py:14-25
async def run(self, message: str):
    yield AgentEvent.agent_start(message)
    ...
    async for event in self._agentic_loop(message):
        yield event
    ...
    yield AgentEvent.agent_end(final_response)
```
- A function with both `async def` and `yield` is an **async generator**. Consume it with
  `async for`.
- Each `yield` hands one value to the consumer and **pauses**. The function resumes when the
  consumer asks for the next item.
- You **can't** use `yield from` in async generators. That's why the code writes
  `async for event in …: yield event` by hand ([agent/agent.py:19-20](https://github.com/mo171/CodingAgent/blob/9190ba2/agent/agent.py#L19-L20)).
- A bare `return` (no value) ends an async generator ([client/llm_client.py:48](https://github.com/mo171/CodingAgent/blob/9190ba2/client/llm_client.py#L48)).
  `return value` is a `SyntaxError` inside async generators.

### 5.4 `async for` over a network stream
```python
# client/llm_client.py:83
async for chunk in response:
```
The OpenAI SDK's stream object implements `__aiter__`/`__anext__`. Each iteration awaits the
next SSE event from the socket.

### 5.5 Async context managers (`async with`)
```python
# main.py:20
async with Agent() as agent:
# agent/agent.py:49-55
async def __aenter__(self) -> Agent:
    return self
async def __aexit__(self, exec_type, exc_val, exc_tb) -> None:
    if self.client:
        await self.client.close()
        self.client = None
```
- `async with X() as x` calls `x = await X().__aenter__()`, runs the body, then
  `await __aexit__(exc_type, exc, tb)`, **even if the body raised**.
- If `__aexit__` returns a truthy value, the exception is suppressed. Here it returns `None`, so
  exceptions propagate (correct).
- Why async? Closing an HTTP client is itself I/O (`await self.client.close()`), so a regular
  `__exit__` couldn't await it.

### 5.6 Async comprehensions
```python
# tests/test_llm_client.py:37-40
return [event async for event in LLMClient()._stream_response(client, {})]
```
Collects an async generator into a list. Only valid inside an `async def`.

### 5.7 Building your own async iterable (in the test)
```python
# tests/test_llm_client.py:9-22
class FakeStream:
    def __aiter__(self):
        async def chunks():
            yield SimpleNamespace(...)
        return chunks()
```
`__aiter__` is a *regular* method that returns an async iterator. An async generator object is
one, so returning `chunks()` works. Also note the **nested function** (`chunks` defined inside a
method).

---

## Part 6: Error handling

### 6.1 Multiple `except` clauses + retry loop
```python
# client/llm_client.py:38-68
for attempt in range(self._max_retries + 1):
    try:
        ...
        return
    except RateLimitError as e:
        if attempt < self._max_retries:
            await asyncio.sleep(2**attempt)
        else:
            yield StreamEvent(type=StreamEventType.ERROR, error=f"Rate limit exceed: {e}")
            return
    except APIConnectionError as e:
        ...
```
- `except SomeError as e` binds the exception object. `f"{e}"` gives its message.
- Order matters when classes are related: Python picks the **first** matching clause. Always put
  subclasses before base classes.
- **Errors as values:** after the last retry, the code yields an `ERROR` *event* instead of
  raising. Downstream code handles errors in the same `async for` loop as normal data, which
  keeps the UI simple.
- Duplication smell: both branches are identical, so it could be `except (RateLimitError, APIConnectionError) as e:`.

### 6.2 Nested try with fallback
```python
# tools/builtin/read_file.py:70-74
try:
    try:
        content = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        content = path.read_text(encoding="latin-1")
    ...
except Exception as e:
    return ToolResult.error_result(f"Failed to read file: {e}")
```
Inner try = expected failure with a plan B. Outer try = **never let a tool crash the agent**:
turn any error into a result the model can read and react to.

### 6.3 Catching a tuple of exceptions
```python
# utils/paths.py:16
except (OSError, IOError):
```
(`IOError` is just an alias of `OSError` in Python 3, so one would do.)

---

## Part 7: Pydantic (validation + JSON schema)

```python
# tools/builtin/read_file.py:8-25
class ReadFileParams(BaseModel):
    path: str = Field(..., description="Path to the file to read ...")
    offset: int = Field(1, ge=1, description="Line number to start reading from (1-based)...")
    limit: int | None = Field(None, ge=1, description="Maximum number of lines to read...")
```
- `BaseModel` subclasses validate **at construction**: `ReadFileParams(**{"path": "a.py", "offset": "3"})`
  coerces `"3"` to `3`; `offset=0` raises `ValidationError` (because of `ge=1`, "greater or equal").
- `Field(...)`: the first positional argument is the default. `...` (the `Ellipsis` object) means
  **required**.
- `model_json_schema(Model)` ([tools/base.py:122](https://github.com/mo171/CodingAgent/blob/9190ba2/tools/base.py#L122)) exports a JSON Schema,
  the exact format LLM function-calling expects. **One class gives you both validation and the
  tool spec.**
- `ValidationError.errors()` ([tools/base.py:89](https://github.com/mo171/CodingAgent/blob/9190ba2/tools/base.py#L89)) returns a list of dicts
  with `loc` (field path tuple) and `msg`.
  `".".join(str(x) for x in error.get("loc", []))` turns `("items", 0, "name")` into `"items.0.name"`.
- Dataclass vs Pydantic: dataclasses **don't validate**. Use dataclasses for internal data you
  trust, Pydantic for untrusted input (like LLM-generated arguments).

---

## Part 8: Strings, f-strings and formatting

```python
# tools/builtin/read_file.py:98
f"{i:6}|{line}"                         # width 6, numbers right-aligned → "    12|code"
# tools/builtin/read_file.py:56
f"File too large ({file_size / (1024*1024):.1f}MB). "   # 1 decimal place
# tools/builtin/read_file.py:57
f"Maximum is {self.MAX_FILE_SIZE / (1024*1024):.0f}MB." # no decimals
# ui/tui.py:159
f"#{call_id[:8]}"                       # slicing inside an f-string
# tools/builtin/read_file.py:30-34: implicit string concatenation
description = (
    "Read the contents of a text file. Returns the file content with line numbers. "
    "For large files, use offset and limit to read specific portions. "
)
```
- Format spec after `:` is `[fill][align][width][.precision][type]`. `{x:>10}` right-aligns,
  `{x:<10}` left-aligns, `{x:,}` adds thousands separators.
- Adjacent string literals inside parentheses are **joined at compile time**, a clean way to write
  long strings.
- Triple-quoted f-strings (`f"""..."""`) are used throughout `prompts/system.py` for multi-line templates.
- `"\n\n".join(parts)` ([prompts/system.py:38](https://github.com/mo171/CodingAgent/blob/9190ba2/prompts/system.py#L38)) builds a string from a
  list. It's much faster than `+=` in a loop.

**Bytes vs str (a real bug from your code, fixed 8 Dec 2026):**
```python
# utils/paths.py:14-15, before the fix
chunk = f.read(8192)        # opened with "rb", so chunk is bytes
return f"\x00" in chunk     # str in bytes → TypeError!
```
The fix: `return b"\x00" in chunk`. In Python 3, text (`str`) and binary (`bytes`) never mix implicitly.

**Always pass `encoding=` on Windows:** `Path.read_text()` with no encoding uses the system
locale, which is `cp1252` on most Windows machines. Reading `ui/tui.py` (it contains `⏺`, `✓`, `•`)
that way fails with `UnicodeDecodeError: 'charmap' codec can't decode byte 0x8f` (hit while
testing these notes). Your `read_file` tool gets this right: it passes `encoding="utf-8"`
explicitly ([read_file.py:72](https://github.com/mo171/CodingAgent/blob/9190ba2/tools/builtin/read_file.py#L72)).

---

## Part 9: Collections and iteration idioms

```python
# tools/builtin/read_file.py:97: enumerate with a custom start
for i, line in enumerate(selected_lines, start=start_idx + 1):

# tools/builtin/read_file.py:94: slicing (end index exclusive, never IndexError)
selected_lines = lines[start_idx:end_idx]

# tools/builtin/read_file.py:87-92: clamping with max/min
start_idx = max(0, params.offset - 1)
end_idx = min(start_idx + params.limit, total_lines)

# prompts/system.py:228: list comprehension with a filter
regular_tools = [t for t in tools if not t.name.startswith("subagent_")]

# ui/tui.py:121-122: set operations on dict views + a generator expression
remaining_keys = set(args.keys() - seen)
ordered.extend((key, args[key]) for key in remaining_keys)

# tools/base.py:101-106: set literal membership (O(1) lookup)
return self.kind in {ToolKind.WRITE, ToolKind.SHELL, ToolKind.NETWORK, ToolKind.MEMORY}

# ui/tui.py:218-245: dict as a switch statement
return {".py": "python", ".js": "javascript", ...}.get(suffix, "text")

# agent/agent.py:44: `or` returns the first truthy operand
response_text or None          # "" → None, "hi" → "hi"

# ui/tui.py:65: same idea for defaults
self.console = console or get_console()
```
- `dict.keys()` returns a **view** that supports set operators (`-`, `&`, `|`) directly:
  `{'a':1,'b':2}.keys() - {'a'}` gives `{'b'}` (verified).
- `x or default` treats *all* falsy values (`""`, `0`, `[]`, `None`) as missing. Use
  `x if x is not None else default` when `0` or `""` are valid values.
- Conditional expression: `A if cond else B` ([client/llm_client.py:91-94](https://github.com/mo171/CodingAgent/blob/9190ba2/client/llm_client.py#L91-L94)).

---

## Part 10: Modules, globals and singletons

```python
# ui/tui.py:48-56: module-level lazy singleton
_console: Console | None = None

def get_console() -> Console:
    global _console
    if _console is None:
        _console = Console(theme=AGENT_THEME, highlight=False)
    return _console
```
- `global _console` is required to **assign** to a module variable inside a function (reading
  doesn't need it).
- A leading underscore means "private to this module" (by convention only).
- Modules are themselves singletons: Python caches them in `sys.modules`, so `config.py` runs
  `load_dotenv()` only once, however many files import it.
- Same lazy pattern on an instance: `LLMClient.get_client()` ([client/llm_client.py:12-18](https://github.com/mo171/CodingAgent/blob/9190ba2/client/llm_client.py#L12-L18)).

**`import config` vs `from config import MODEL`:**
- `context/manager.py` does `import config` → `config.MODEL` is looked up at use time (it sees
  changes if a test patches `config.MODEL`).
- `llm_client.py` does `from config import API_KEY, BASE_URL, MODEL` → copies the values **at
  import time**. Patching `config.MODEL` later won't affect it. This matters when you write tests.

**`if __name__ == "__main__":`**: `main.py:66` calls `main()` without this guard, so importing
`main` runs the CLI. Always guard entry points.

---

## Part 11: Standard library tools used

| Module | Where | What for |
|---|---|---|
| `pathlib.Path` | `utils/paths.py`, `read_file.py`, `tui.py` | OOP paths: `/` operator joins, `.exists()`, `.is_file()`, `.stat().st_size`, `.read_text()`, `.suffix`, `.resolve()`, `.relative_to()` |
| `open(path, "rb")` + `with` | [utils/paths.py:13](https://github.com/mo171/CodingAgent/blob/9190ba2/utils/paths.py#L13) | Binary read; `with` closes the file automatically (sync context manager) |
| `re` | [ui/tui.py:190, 201](https://github.com/mo171/CodingAgent/blob/9190ba2/ui/tui.py#L190) | `re.match(r"^\s*(\d+)\|(.*)$", line)` with capture groups, read with `m.group(1)`; `m.end()` gives the index after the match |
| `datetime` | [prompts/system.py:58-63](https://github.com/mo171/CodingAgent/blob/9190ba2/prompts/system.py#L58-L63) | `now.strftime("%A, %B %d, %Y")` → "Tuesday, December 08, 2026" |
| `platform`, `sys.platform`, `os.environ.get` | [prompts/system.py:59, 71-81](https://github.com/mo171/CodingAgent/blob/9190ba2/prompts/system.py#L71-L81) | Environment detection |
| `abc` | `tools/base.py` | Abstract base classes |
| `enum` | events / response / base | Enums |
| `dataclasses` | many | Data classes |
| `asyncio` | main, llm_client, test | Event loop, sleep |
| `types.SimpleNamespace` | test | Quick objects with attributes: `SimpleNamespace(a=1).a == 1` |
| `unittest` | test | `TestCase`, `assertEqual`, `unittest.main()` |

## Part 12: Third-party libraries

| Library | Used for | Key API in the repo |
|---|---|---|
| `openai` | LLM calls | `AsyncOpenAI(api_key, base_url)`, `client.chat.completions.create(**kwargs)`, `RateLimitError`, `APIConnectionError`, `await client.close()` |
| `click` | CLI | `@click.command()`, `@click.argument("prompt", required=False)` |
| `rich` | Terminal UI | `Console(theme=…)`, `Theme`, `Rule`, `Text`, `Text.assemble((text, style), …)`, `Panel`, `Table.grid`, `Group`, `Syntax`, `Markdown`, `Prompt.ask`, `box.ROUNDED` |
| `pydantic` | Tool params | `BaseModel`, `Field`, `ValidationError`, `model_json_schema` |
| `tiktoken` | Token counting | `encoding_for_model`, `get_encoding("cl100k_base")`, `.encode` |
| `python-dotenv` | Config | `load_dotenv()` |

---

## Part 13: Algorithms in the code

### Binary search for truncation: [utils/text.py:68-79](https://github.com/mo171/CodingAgent/blob/9190ba2/utils/text.py#L68-L79)
```python
low, high = 0, len(text)
while low < high:
    mid = (low + high + 1) // 2          # +1 rounds up, so the loop always makes progress
    if count_tokens(text[:mid], model) <= target_tokens:
        low = mid                        # mid fits: the answer is ≥ mid
    else:
        high = mid - 1                   # mid too big: the answer is < mid
return text[:low] + suffix
```
- Finds the **longest prefix** whose token count fits. Token count grows with prefix length
  (monotonic), which is what makes binary search valid.
- O(log n) tokenizer calls. For a 100k-character string that's about 17 calls instead of 100k.
- Why `(low + high + 1) // 2`? With `low = mid`, rounding down could leave `mid == low` forever
  (an infinite loop). This is the classic "upper mid" trick.

### Greedy line packing: [utils/text.py:49-65](https://github.com/mo171/CodingAgent/blob/9190ba2/utils/text.py#L49-L65)
Add whole lines until the next one wouldn't fit. Simple, and it keeps the output readable (it
never cuts a line in half).

### Exponential backoff: [client/llm_client.py:51](https://github.com/mo171/CodingAgent/blob/9190ba2/client/llm_client.py#L51)
`2**attempt` gives 1, 2, 4 seconds. Production systems add **jitter** (`random.uniform(0, 2**attempt)`)
so that many clients don't retry at the same instant (the "thundering herd" problem).

---

## Quick self-quiz (answers at the bottom)
1. Why does `AgentEvent` use `field(default_factory=dict)` instead of `= {}`?
2. What does `async with Agent() as agent` call, in order?
3. Why can't `Agent.run` use `yield from self._agentic_loop(message)`?
4. What is `ReadFileTool.schema`: an instance, a class, or a property?
5. What will `ToolKind.READ == "read"` return, and why?
6. What's the difference between `import config` and `from config import MODEL` for testing?
7. Why is `(low + high + 1) // 2` used instead of `(low + high) // 2`?
8. What does `Field(...)` mean in Pydantic?
9. `"" or None` evaluates to? `0 or 5`?
10. Why does `prompts/system.py` import fine on Python 3.14 even though `Config` is undefined?

<details><summary>Answers</summary>

1. A `{}` default would be one dict shared by all instances; dataclasses reject it. The factory makes a new dict per instance.
2. `Agent.__init__` → `await __aenter__()` (its return value is bound to `agent`) → body → `await __aexit__(exc_type, exc, tb)`.
3. `yield from` isn't allowed in async generators. You must write `async for e in …: yield e`.
4. A class (`ReadFileParams`). The class attribute shadows the base class's property.
5. `True`: the `str` mixin makes members real strings, and the tuple value `("read",)` is unpacked into `str("read")`.
6. `import config` reads `config.MODEL` at use time (patchable); `from config import MODEL` copies the value at import time.
7. To avoid an infinite loop when `low = mid` and `high = low + 1`.
8. Required field: no default.
9. `None`; `5`.
10. PEP 649: annotations are evaluated lazily in 3.14. Only reading `__annotations__` triggers the `NameError`.
</details>
