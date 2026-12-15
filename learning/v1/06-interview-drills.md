# 06 · Interview Drills: Locate, Predict, Build

Three kinds of practice:
- **A. Locate:** "Where is X?" Answer with file + line, out loud, in under 5 seconds.
- **B. Predict:** "What happens if I change Y?" Answer with the chain of effects.
- **C. Build:** live-coding feature exercises, from easy to hard, each with a solution.

Cover the answers, say yours, then check.

> **The solution code in section C was tested** (8 Dec 2026) on a throwaway copy of the repo,
> with Bugs 1–10 fixed, against a fake OpenAI stream (no network). Results: one turn with two
> parallel tool calls whose JSON arrived in fragments produced history
> `system, user, assistant(tool_calls), tool, tool, assistant`; unknown tools and broken JSON
> came back as `Error: …` tool results; loop detection fired after 3 identical calls; trimming
> kept the first user message; the real `TUI` rendered the tool panels and the line
> `tokens: 200 in / 20 out (80 cached)`; the Exercise 7 tests + the original test passed (3/3).
> Exercise 2 (REPL) was **not** run, because it needs keyboard input.
> Testing caught two mistakes in an earlier draft of these notes, both now fixed: treating `{}`
> as invalid JSON, and injecting the loop-breaker message before the tool results.

---

## A. Locate (rapid fire)

| # | Question | Answer |
|---|---|---|
| 1 | Where does the program start? | `main.py:66` calls `main()`; Click parses args at `main.py:49-51` |
| 2 | Where is the event loop started? | `main.py:60`, `asyncio.run(cli.run_single(prompt))` |
| 3 | Where is the API key read? | `config.py:8` (`os.getenv("API_KEY")` after `load_dotenv()` on line 5) |
| 4 | Where is the OpenAI client created? | `client/llm_client.py:12-18`, `get_client()` (lazy) |
| 5 | Where is the HTTP request actually sent? | `client/llm_client.py:78` (stream) / `:123` (non-stream), `client.chat.completions.create(**kwargs)` |
| 6 | Where are retries handled? | `client/llm_client.py:38-68`; backoff `2**attempt` on line 51 |
| 7 | Where are SSE chunks parsed? | `client/llm_client.py:83-110`, `_stream_response` |
| 8 | Where is token usage parsed? | `client/llm_client.py:84-95` (stream), `:131-143` (non-stream) |
| 9 | Where do API events become agent events? | `agent/agent.py:33-41`, `_agentic_loop` |
| 10 | Where is the user's message added to history? | `agent/agent.py:16` → `context/manager.py:29-39` |
| 11 | Where is the assistant reply saved? | `agent/agent.py:43-45` → `context/manager.py:41-51` |
| 12 | Where is the final message list built? | `context/manager.py:53-67`, `get_messages()` |
| 13 | Where is the system prompt created? | `prompts/system.py:6-38`; called once at `context/manager.py:25` |
| 14 | Where does the model learn today's date / OS? | `prompts/system.py:56-68`, `_get_environment_section` |
| 15 | Where's the prompt-injection defense? | `prompts/system.py:110` (security section, rule 4) |
| 16 | Where are tokens counted? | `utils/text.py:13-19`, `count_tokens` (tiktoken) |
| 17 | Where is text truncated to a token budget? | `utils/text.py:26-79` |
| 18 | Where is a tool's JSON schema generated? | `tools/base.py:118-146`, `to_openai_schema` (uses `model_json_schema`) |
| 19 | Where's the read_file token cap? | `tools/builtin/read_file.py:40` (`MAX_OUTPUT_TOKENS = 25000`) |
| 20 | Which tools need approval? | `tools/base.py:100-106`, `is_mutating` (WRITE, SHELL, NETWORK, MEMORY) |
| 21 | Where is the approval prompt UI? | `ui/tui.py:530-566`, `handle_confirmation` |
| 22 | Where are streamed tokens printed? | `ui/tui.py:96-97`, `stream_assistant_delta` (called from `main.py:37`) |
| 23 | Where is the colour theme? | `ui/tui.py:21-46`, `AGENT_THEME` |
| 24 | Where is the HTTP client closed? | `agent/agent.py:52-55` (`__aexit__`) → `client/llm_client.py:20-23` |
| 25 | Where are errors shown to the user? | `main.py:43-45` (`AGENT_ERROR` → red text) |
| 26 | Where is the compaction prompt? | `prompts/system.py:289-315` |
| 27 | Where's the binary-file check? | `utils/paths.py:11-17` (NUL byte in the first 8 KB) |
| 28 | Where are relative paths resolved? | `utils/paths.py:4-9`, `resolve_path` |
| 29 | Where would you plug in the `tools` param? | `client/llm_client.py:36` (the commented `# "tools":`) |
| 30 | Where's the unit test and what does it check? | `tests/test_llm_client.py`: a usage-only chunk produces a final `MESSAGE_COMPLETE` with the right `TokenUsage` |

---

## B. Predict ("what changes the output?")

| If you change… | Then… |
|---|---|
| `MODEL` in `.env` | A different model answers; the tokenizer may fall back to `cl100k_base`, so local token counts are approximate |
| `BASE_URL` in `.env` | Requests go to a different provider; no code change needed (OpenAI-compatible) |
| Text in `_get_operational_section` | Reply style changes (for example removing "fewer than 3 lines" makes replies longer) |
| The order of sections in `get_system_prompt` | Emphasis shifts; the cache prefix changes once |
| `get_messages()` to skip the system prompt | The model loses identity, rules and environment, so it behaves like a generic chatbot |
| `stream=True` → `False` at `agent/agent.py:33` | Nothing is printed: `_non_stream_response` yields only `MESSAGE_COMPLETE`, which the agent ignores |
| `_max_retries = 0` | One attempt; a 429 immediately becomes an `ERROR` event |
| `2**attempt` → `attempt` | Linear backoff (0s, 1s, 2s): retries hammer the API sooner |
| Remove `if not chunk.choices: continue` | `IndexError` on the final usage chunk (its `choices` is empty) |
| Remove `markup=False` in `stream_assistant_delta` | Model text like `[bold]` or `[/]` is read as Rich markup: odd colours or a `MarkupError` crash |
| Remove `end=""` in `stream_assistant_delta` | Every token prints on its own line |
| `MAX_OUTPUT_TOKENS` 25000 → 2000 | Large files come back truncated with the suffix; the model has to page with `offset`/`limit` |
| `f"{i:6}\|{line}"` format in read_file | The TUI regex `^\s*(\d+)\|(.*)$` stops matching, so no syntax-highlighted panel (and the `None` unpack bug, #17) |
| `ToolKind` of a tool to `WRITE` | `is_mutating` → True, so `get_confirmation` returns a confirmation and the border colour becomes `tool.write` (yellow) |
| `run_single` to reuse one Agent across calls | Conversation memory persists between messages |
| Remove `async with` in `run_single` | The HTTP client is never closed; you may see "unclosed client session" warnings |
| Add an `AGENT_START` branch in `main.py` | You can show "thinking…" before the first token |
| Delete `from __future__ import annotations` in `agent/events.py` | Still imports on 3.14 (lazy annotations); on 3.12 it's a `NameError` for `-> AgentEvent` |

---

## C. Build: live-coding exercises

Do them **in order**: each builds on the previous one. Time yourself.

### Exercise 0 (10 min): make it run again (✅ done on 8 Dec 2026; to practise, run `git stash` or check out commit `dca5703` and redo it)
Fix Bugs 1, 2, 3 from [05-bugs-and-gaps.md](05-bugs-and-gaps.md). Then
`python main.py "say hi in 3 words"` should print a reply and `echo $LASTEXITCODE` (PowerShell)
should show `0`.

---

### Exercise 1 (15 min): show token usage after each reply
**Goal:** after the answer, print `tokens: 1234 in / 56 out (1000 cached)`.

**Where the data is:** `StreamEvent(MESSAGE_COMPLETE).usage`, which the agent currently ignores.

**Solution:**
```python
# client/llm_client.py, inside chat_completion's kwargs (OpenAI only sends usage in streams if asked)
if stream:
    kwargs["stream_options"] = {"include_usage": True}

# agent/agent.py
from client.response import StreamEventType, TokenUsage

class Agent:
    def __init__(self):
        ...
        self.usage = TokenUsage()                    # running total for this agent

    async def run(self, message: str):
        ...
        yield AgentEvent.agent_end(final_response, self.usage)

    async def _agentic_loop(self, message: str):
        ...
            elif event.type == StreamEventType.MESSAGE_COMPLETE and event.usage:
                self.usage = self.usage + event.usage   # TokenUsage.__add__

# main.py, in the AGENT_END branch
usage = event.data.get("usage")
if usage:
    console.print(
        f"[muted]tokens: {usage['prompt_tokens']} in / {usage['completion_tokens']} out "
        f"({usage['cached_tokens']} cached)[/muted]"
    )
```
**Talking point:** `agent_end` already accepts `usage` and serialises it with `__dict__`.
The plumbing was designed for this.

---

### Exercise 2 (20 min): interactive REPL mode
**Goal:** `python main.py` with no prompt opens a chat loop; `/exit` quits; `/clear` resets
history; memory persists across turns.

**Solution:**
```python
# context/manager.py
def clear(self) -> None:
    self._messages.clear()

# main.py
class CLI:
    async def run_interactive(self) -> None:
        async with Agent() as agent:                 # ONE agent, so history persists
            self.agent = agent
            self.tui.print_welcome("Coding Agent", ["Type /help for commands, /exit to quit"])
            while True:
                try:
                    # input() blocks; run it in a thread so the event loop stays free
                    user_input = await asyncio.to_thread(input, "\n> ")
                except (EOFError, KeyboardInterrupt):
                    break
                user_input = user_input.strip()
                if not user_input:
                    continue
                if user_input in {"/exit", "/quit"}:
                    break
                if user_input == "/clear":
                    agent.context_manager.clear()
                    console.print("[success]History cleared[/success]")
                    continue
                if user_input == "/help":
                    self.tui.show_help()
                    continue
                await self._process_message(user_input)

@click.command()
@click.argument("prompt", required=False)
def main(prompt: str | None):
    cli = CLI()
    if prompt:
        result = asyncio.run(cli.run_single(prompt))
        if result is None:
            sys.exit(1)
    else:
        asyncio.run(cli.run_interactive())

if __name__ == "__main__":
    main()
```
**Talking points:** why `asyncio.to_thread(input)` (a blocking call inside async code freezes
the loop); why one `Agent` (the context lives inside it); `/clear` only clears history and keeps
the system prompt.

---

### Exercise 3 (60–90 min): the real agentic loop with tools ⭐
**This is the big one. Practise it until you can do it from memory.**

**Goal:** the model can call `read_file`, see the result, and keep going until it answers.

**Prerequisite:** Bugs 4–8 fixed (✅ done on 8 Dec 2026, so the tool layer works).

**Step 1: transport types** (`client/response.py`)
```python
@dataclass
class ToolCall:
    call_id: str
    name: str
    arguments: str          # raw JSON string from the model

class StreamEventType(str, Enum):
    TEXT_DELTA = "text_delta"
    TOOL_CALL = "tool_call"                 # new
    MESSAGE_COMPLETE = "message_complete"
    ERROR = "error"

@dataclass
class StreamEvent:
    type: StreamEventType
    text_delta: TextDelta | None = None
    tool_call: ToolCall | None = None       # new
    error: str | None = None
    finish_reason: str | None = None
    usage: TokenUsage | None = None
```

**Step 2: send tools and accumulate streamed tool-call fragments** (`client/llm_client.py`)
```python
async def chat_completion(self, messages, tools: list[dict[str, Any]] | None = None, stream: bool = True):
    client = self.get_client()
    kwargs = {"model": MODEL, "messages": messages, "stream": stream}
    if tools:
        kwargs["tools"] = tools
    ...  # retry loop unchanged

# inside _stream_response, before the loop:
tool_calls: dict[int, dict[str, str]] = {}

# inside the loop, after the delta.content block:
if delta.tool_calls:
    for tc in delta.tool_calls:
        slot = tool_calls.setdefault(tc.index, {"id": "", "name": "", "arguments": ""})
        if tc.id:
            slot["id"] = tc.id
        if tc.function and tc.function.name:
            slot["name"] = tc.function.name
        if tc.function and tc.function.arguments:
            slot["arguments"] += tc.function.arguments      # JSON arrives in pieces

# after the loop, before MESSAGE_COMPLETE:
for _, slot in sorted(tool_calls.items()):
    yield StreamEvent(
        type=StreamEventType.TOOL_CALL,
        tool_call=ToolCall(slot["id"], slot["name"], slot["arguments"]),
    )
```

**Step 3: a registry** (new file `tools/registry.py`)
```python
from tools.base import Tool
from tools.builtin.read_file import ReadFileTool

class ToolRegistry:
    def __init__(self, tools: list[Tool]) -> None:
        self._tools = {tool.name: tool for tool in tools}

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def all(self) -> list[Tool]:
        return list(self._tools.values())

    def openai_tools(self) -> list[dict]:
        return [{"type": "function", "function": t.to_openai_schema()} for t in self._tools.values()]

def default_registry() -> ToolRegistry:
    return ToolRegistry([ReadFileTool()])
```

**Step 4: context supports tool messages** (`context/manager.py`)
```python
@dataclass
class MessageItem:
    role: str
    content: str
    token_count: int | None = None
    tool_calls: list[dict[str, Any]] | None = None    # on assistant messages
    tool_call_id: str | None = None                   # on tool messages

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {"role": self.role}
        if self.content or self.role == "tool":
            result["content"] = self.content
        if self.tool_calls:
            result["tool_calls"] = self.tool_calls
        if self.tool_call_id:
            result["tool_call_id"] = self.tool_call_id
        return result

class ContextManager:
    def add_assistant_message(self, content: str | None, tool_calls: list[dict[str, Any]] | None = None) -> None:
        self._messages.append(MessageItem(
            role="assistant",
            content=content or "",
            token_count=count_tokens(content or "", self._model_name),
            tool_calls=tool_calls,
        ))

    def add_tool_result(self, tool_call_id: str, content: str) -> None:
        self._messages.append(MessageItem(
            role="tool",
            content=content,
            token_count=count_tokens(content, self._model_name),
            tool_call_id=tool_call_id,
        ))
```

**Step 5: agent events** (`agent/events.py`)
```python
class AgentEventType(str, Enum):
    ...
    TOOL_CALL_START = "tool_call_start"
    TOOL_CALL_COMPLETE = "tool_call_complete"

    # inside AgentEvent:
    @classmethod
    def tool_call_start(cls, call_id: str, name: str, kind: str | None, arguments: dict[str, Any]) -> AgentEvent:
        return cls(type=AgentEventType.TOOL_CALL_START,
                   data={"call_id": call_id, "name": name, "kind": kind, "arguments": arguments})

    @classmethod
    def tool_call_complete(cls, call_id: str, name: str, kind: str | None, result: ToolResult) -> AgentEvent:
        return cls(type=AgentEventType.TOOL_CALL_COMPLETE,
                   data={"call_id": call_id, "name": name, "kind": kind, "result": result})
```
(`ToolResult` in the annotation needs no import at runtime, because the file has
`from __future__ import annotations`. Add `from tools.base import ToolResult` anyway, for type checkers.)

**Step 6: the loop** (`agent/agent.py`)
```python
import json
from pathlib import Path
from client.response import StreamEventType, ToolCall
from tools.base import ToolInvocation, ToolResult
from tools.registry import default_registry

MAX_TURNS = 25

class Agent:
    def __init__(self):
        self.client = LLMClient()
        self.registry = default_registry()
        self.context_manager = ContextManager()   # optionally pass registry.all() into the system prompt
        self.cwd = Path.cwd()

    async def _agentic_loop(self) -> AsyncGenerator[AgentEvent, None]:
        for _turn in range(MAX_TURNS):
            response_text = ""
            tool_calls: list[ToolCall] = []

            async for event in self.client.chat_completion(
                self.context_manager.get_messages(), tools=self.registry.openai_tools()
            ):
                if event.type == StreamEventType.TEXT_DELTA and event.text_delta:
                    response_text += event.text_delta.content
                    yield AgentEvent.text_delta(event.text_delta.content)
                elif event.type == StreamEventType.TOOL_CALL and event.tool_call:
                    tool_calls.append(event.tool_call)
                elif event.type == StreamEventType.ERROR:
                    yield AgentEvent.agent_error(event.error or "Unknown error", {})
                    return

            # 1. record what the model said (text AND tool requests) - order matters for the API
            self.context_manager.add_assistant_message(
                response_text or None,
                tool_calls=[
                    {"id": tc.call_id, "type": "function",
                     "function": {"name": tc.name, "arguments": tc.arguments}}
                    for tc in tool_calls
                ] or None,
            )
            if response_text:
                yield AgentEvent.text_complete(response_text)

            # 2. no tool calls means the model is done
            if not tool_calls:
                return

            # 3. run each tool, show it, feed the result back
            for tc in tool_calls:
                tool = self.registry.get(tc.name)
                kind = tool.kind.value if tool else None
                args = _parse_args(tc.arguments)             # None = invalid JSON
                yield AgentEvent.tool_call_start(tc.call_id, tc.name, kind, args or {})
                result = await self._execute_tool(tc, args)
                yield AgentEvent.tool_call_complete(tc.call_id, tc.name, kind, result)
                self.context_manager.add_tool_result(
                    tc.call_id,
                    result.output if result.success else f"Error: {result.error}\n{result.output}".strip(),
                )
            # loop: the model now sees the tool results

        yield AgentEvent.agent_error(f"Stopped after {MAX_TURNS} turns", {})

    async def _execute_tool(self, tc: ToolCall, args: dict | None) -> ToolResult:
        tool = self.registry.get(tc.name)
        if tool is None:
            return ToolResult.error_result(f"Unknown tool: {tc.name}")
        if args is None:                             # NOT `if not args`: {} is valid (no arguments)
            return ToolResult.error_result(f"Arguments were not valid JSON: {tc.arguments[:200]}")
        errors = tool.validate_params(args)
        if errors:
            return ToolResult.error_result("Invalid arguments: " + "; ".join(errors))
        try:
            return await tool.execute(ToolInvocation(params=args, cwd=self.cwd))
        except Exception as e:                       # a tool must never crash the agent
            return ToolResult.error_result(f"{tc.name} crashed: {e}")


def _parse_args(raw: str) -> dict | None:
    try:
        value = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None
```
(Change `run()` to call `self._agentic_loop()` with no argument.)

**Step 7: render tool events** (`main.py`, inside `_process_message`)

First fix a TUI bug that only shows up now: `_render_args_table` ([ui/tui.py:138-139](https://github.com/mo171/CodingAgent/blob/9190ba2/ui/tui.py#L138-L139))
converts only `bool` to `str`, so an int argument like `"limit": 2` raises
`rich.errors.NotRenderableError: unable to render int`. Change it to
`if not isinstance(value, str): value = str(value)`.
```python
elif event.type == AgentEventType.TOOL_CALL_START:
    if assistant_streaming:                      # close the text block before drawing a panel
        self.tui.end_assistant()
        assistant_streaming = False
    d = event.data
    self.tui.tool_call_start(d["call_id"], d["name"], d["kind"], d["arguments"])
elif event.type == AgentEventType.TOOL_CALL_COMPLETE:
    d, r = event.data, event.data["result"]
    self.tui.tool_call_complete(d["call_id"], d["name"], d["kind"], r.success, r.output,
                                r.error, r.metadata, None, r.truncated, None)
```

**Questions the interviewer will ask, and answers:**
- *Why add the assistant message with `tool_calls` before the tool messages?* The API requires
  every `tool` message to follow an assistant message containing the matching `tool_call_id`.
  Otherwise you get a 400.
- *Why return errors as tool results instead of raising?* The model can read the error and fix
  its call (wrong path, bad args). An exception would end the whole run.
- *Why `MAX_TURNS`?* Cost and safety: a confused model can loop forever.
- *How would you run tools in parallel?* Read-only tools can use
  `results = await asyncio.gather(*(self._execute_tool(tc, args) for ...))`. Mutating tools stay
  sequential (and need approval).
- *Where does approval go?* Before `tool.execute`:
  `if (conf := await tool.get_confirmation(invocation)) and not self.tui.handle_confirmation(conf): return ToolResult.error_result("User denied")`.
  (The agent shouldn't own the TUI, so in a clean design you'd yield an `APPROVAL_REQUIRED`
  event and receive the answer back, for example through an `asyncio.Future` or a callback passed in.)

---

### Exercise 4 (25 min): add a `list_dir` tool
The TUI already has a `list_dir` renderer reading `metadata["path"]` and `metadata["entries"]`
([ui/tui.py:360-381](https://github.com/mo171/CodingAgent/blob/9190ba2/ui/tui.py#L360-L381)), so your tool must produce those keys.

```python
# tools/builtin/list_dir.py
from pydantic import BaseModel, Field
from tools.base import Tool, ToolInvocation, ToolKind, ToolResult
from utils.paths import resolve_path

class ListDirParams(BaseModel):
    path: str = Field(".", description="Directory to list (relative to working directory or absolute)")
    include_hidden: bool = Field(False, description="Include entries whose names start with '.'")

class ListDirTool(Tool):
    name = "list_dir"
    description = "List files and folders in a directory. Folders end with '/'."
    kind = ToolKind.READ
    schema = ListDirParams
    MAX_ENTRIES = 500

    async def execute(self, invocation: ToolInvocation) -> ToolResult:
        params = ListDirParams(**invocation.params)
        path = resolve_path(invocation.cwd, params.path)
        if not path.is_dir():
            return ToolResult.error_result(f"Not a directory: {path}")

        entries = sorted(path.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        if not params.include_hidden:
            entries = [e for e in entries if not e.name.startswith(".")]

        lines = [f"{e.name}/" if e.is_dir() else e.name for e in entries[: self.MAX_ENTRIES]]
        if len(entries) > self.MAX_ENTRIES:
            lines.append(f"... and {len(entries) - self.MAX_ENTRIES} more entries")

        return ToolResult.success_result(
            "\n".join(lines) or "(empty directory)",
            metadata={"path": str(path), "entries": len(entries)},
        )
```
Then register it in `default_registry()`. **Talking points:** the sort key `(not is_dir, name)`
puts folders first, because `False < True`; the entry cap is a context budget; `kind = READ`
means no approval needed.

---

### Exercise 5 (30 min): keep the context under budget
**Goal:** never send more than `budget` tokens; drop the oldest turns but keep the original goal.

```python
# context/manager.py
def total_tokens(self) -> int:
    system = count_tokens(self._system_prompt, self._model_name) if self._system_prompt else 0
    return system + sum(m.token_count or 0 for m in self._messages)

def trim_to_budget(self, budget: int) -> int:
    """Drop the oldest messages after the first user message. Returns how many were dropped."""
    dropped = 0
    while self.total_tokens() > budget and len(self._messages) > 2:
        self._messages.pop(1)          # index 0 = the first user message (the goal): keep it
        dropped += 1
        # never leave a 'tool' message without its assistant tool_calls message before it
        while len(self._messages) > 1 and self._messages[1].role == "tool":
            self._messages.pop(1)
            dropped += 1
    return dropped
```
Call it at the start of each loop turn: `self.context_manager.trim_to_budget(100_000)`.

**Level up (compaction):** when over budget, send the history plus `get_compression_prompt()` to
the model, then replace `_messages` with `[first_user_message, MessageItem("user", summary)]`.

**Talking points:** cache the system prompt token count (it doesn't change); keep tool-call
pairs intact; leave room for the reply (budget = window − max output tokens); prefer clearing old
*tool outputs* first, since they're big and rarely needed again.

---

### Exercise 6 (20 min): loop detection
```python
# agent/agent.py
from collections import deque
from prompts.system import create_loop_breaker_prompt

# in __init__
self._recent_calls: deque[tuple[str, str]] = deque(maxlen=3)

# at the END of each turn, AFTER the tool results were added to the context
# (a user message between an assistant tool_calls message and its tool results is an API error)
for tc in tool_calls:
    self._recent_calls.append((tc.name, tc.arguments))
if len(self._recent_calls) == 3 and len(set(self._recent_calls)) == 1:
    name, args = self._recent_calls[0]
    self.context_manager.add_user_message(
        create_loop_breaker_prompt(f"Called {name} with {args} three times in a row.")
    )
    self._recent_calls.clear()
```
**Talking points:** `deque(maxlen=3)` automatically forgets old items; `set()` of identical
tuples has length 1; the loop breaker is injected as context to steer the model (context
engineering as control flow).

---

### Exercise 7 (15 min): unit-test the ContextManager (no network)
```python
# tests/test_context_manager.py
import unittest
from context.manager import ContextManager

class ContextManagerTests(unittest.TestCase):
    def test_messages_start_with_system_then_history_in_order(self):
        cm = ContextManager()
        cm.add_user_message("hi")
        cm.add_assistant_message("hello")
        roles = [m["role"] for m in cm.get_messages()]
        self.assertEqual(roles, ["system", "user", "assistant"])

    def test_token_count_is_cached_on_insert(self):
        cm = ContextManager()
        cm.add_user_message("hello world")
        self.assertGreater(cm._messages[0].token_count, 0)

if __name__ == "__main__":
    unittest.main()
```
This test would have caught Bug 1 (crash) and Bug 2 (wrong role) instantly. Both are fixed now, so it passes; keep it to stop them coming back.

---

## D. Design questions (whiteboard; no code)

1. **"How would you add sub-agents?"** A tool named `subagent_explore` whose `execute` creates a
   *new* `Agent` with its own `ContextManager` (isolated context), a restricted registry
   (read-only tools), and a focused system prompt. It runs that agent's loop and returns only its
   final text as the `ToolResult`. Benefits: the parent's context stays small, and exploration
   can run in parallel (`asyncio.gather`). The system prompt already separates `subagent_*` tools
   ([prompts/system.py:228-249](https://github.com/mo171/CodingAgent/blob/9190ba2/prompts/system.py#L228-L249)).
2. **"How would you add MCP servers?"** An MCP client lists remote tools (each comes with a JSON
   schema). Wrap each in a `Tool` subclass with `kind = ToolKind.MCP` and `schema` = the raw dict.
   `to_openai_schema()` already handles dict schemas ([tools/base.py:136-144](https://github.com/mo171/CodingAgent/blob/9190ba2/tools/base.py#L136-L144)).
   `execute` forwards the call over MCP.
3. **"How would you save and resume sessions?"** Serialise `ContextManager._messages` (dataclasses →
   `asdict` → JSON) plus the model and cwd to `~/.agent/sessions/<id>.json`; `/resume <id>` loads
   them back. Checkpoints = snapshots of the files the agent touched, plus the message index.
4. **"How would you support a web UI?"** Keep `Agent` unchanged; write a FastAPI websocket
   endpoint that does `async for event in agent.run(msg): await ws.send_json(asdict(event))`.
   This is the payoff of the event architecture.
5. **"How do you know the agent is good?"** Evals: a fixed set of tasks (for example "find the
   function that does X", "fix this failing test") with automatic checks; track success rate,
   turns, tokens and cost per task across prompt or model changes.
6. **"How do you cut cost?"** Prompt caching (stable prefix), smaller models for sub-agents,
   tool-output budgets, compaction, `max_tokens` caps, and stopping early on loops.

---

## E. Your 2-minute walkthrough script

Practise saying this while scrolling through the files:

1. *"Entry is `main.py`: a Click command. It calls `asyncio.run` on `CLI.run_single`, which opens
   the `Agent` as an async context manager so the HTTP client always gets closed."*
2. *"`Agent.run` is an async generator. It yields `AgentEvent`s: start, text deltas, complete,
   end. The CLI routes each event type to the Rich-based `TUI`, so the agent never prints."*
3. *"Before calling the model, the agent records the user message in the `ContextManager`, which
   stores `MessageItem`s with cached token counts and builds the final list: system prompt first,
   then history."*
4. *"The system prompt is assembled from sections (identity, environment grounding, tools,
   AGENTS.md rules, security, instructions, memory, operations), and optional sections are only
   included when present."*
5. *"`LLMClient` wraps `AsyncOpenAI` with lazy init, and streams SSE chunks into typed
   `StreamEvent`s. It retries rate limits and connection errors with exponential backoff, and
   returns errors as events instead of raising."*
6. *"The tool layer is an abstract `Tool` with a Pydantic params model. That one class gives me
   input validation and the JSON schema for function calling. `read_file` shows the
   context-budget patterns: size and binary gates, pagination, a 25k-token cap with explicit
   truncation markers, and line numbers so the model can cite and edit precisely."*
7. *"Next is the multi-turn loop: send tool schemas, accumulate streamed tool-call fragments,
   execute with approval for mutating kinds, append tool results, and repeat until there are no
   tool calls, with a turn cap, compaction and loop detection."*
