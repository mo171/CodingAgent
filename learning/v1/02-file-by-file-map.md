# 02 · File-by-File Map

For every file: **purpose → every symbol → who uses it → "if you change X, then Y"**.
The "change impact" rows are what interviewers probe when they say *"what happens if…"*.

Legend: 🐛 = open bug, ✅ = bug fixed on 8 Dec 2026 (details for both in [05-bugs-and-gaps.md](05-bugs-and-gaps.md)), 💤 = written but not used yet.

---

## `config.py` (20 lines)

**Purpose:** load secrets and settings from `.env` into module-level constants, plus a small
`Config` dataclass for the system prompt.

| Line | Symbol | Meaning |
|---|---|---|
| [5](https://github.com/mo171/CodingAgent/blob/9190ba2/config.py#L5) | `load_dotenv()` | Reads `.env` in the current directory into `os.environ`. It does **not** override variables that are already set in the shell. |
| [8](https://github.com/mo171/CodingAgent/blob/9190ba2/config.py#L8) | `API_KEY` | `os.getenv` returns `None` if missing, so you only find out later, at request time. |
| [9](https://github.com/mo171/CodingAgent/blob/9190ba2/config.py#L9) | `BASE_URL` | Lets you point the OpenAI SDK at any compatible server (OpenRouter, Groq, Ollama, vLLM, Together, …). |
| [10](https://github.com/mo171/CodingAgent/blob/9190ba2/config.py#L10) | `MODEL` | Model id string sent in every request. Also used to pick a tokenizer. |
| [15-20](https://github.com/mo171/CodingAgent/blob/9190ba2/config.py#L15-L20) | `@dataclass Config` | `model_name`, `cwd` (`field(default_factory=Path.cwd)`, so it's evaluated per instance), `developer_instructions`, `user_instructions`. Added 8 Dec 2026 to fix Bug 1: `prompts/system.py` reads exactly these attributes. |

**Used by:** `client/llm_client.py` (`from config import …`), `context/manager.py` (`import config`, then `config.Config()`).

**Change impact**
- Change `MODEL` in `.env`: a different model answers. `count_tokens` tries `tiktoken.encoding_for_model(MODEL)` and falls back to `cl100k_base` for non-OpenAI names, so token counts become approximate.
- Delete `.env`: `API_KEY=None`, and the OpenAI SDK raises `OpenAIError` ("api_key must be set") when the client is created in `get_client()`.
- `.env` is in `.gitignore`, so secrets are not committed. ✅

**Interview angle:** "Why module constants *and* a `Config` class?" The constants are simple but
can't be overridden per run. `Config` is the start of the upgrade: today only the system prompt
uses it. The next step is to pass one `Config` into `Agent`, so `LLMClient` stops importing the
constants directly. That makes tests and a `/model` command easy. Note the defaults
(`model_name = MODEL`) are read once, when the class is defined.

---

## `main.py` (66 lines): the CLI entry point

**Purpose:** parse the command line, run the agent, and route events to the UI.

| Line | Symbol | Meaning |
|---|---|---|
| [11](https://github.com/mo171/CodingAgent/blob/9190ba2/main.py#L11) | `console = get_console()` | Module-level shared Rich console (used for printing errors). |
| [13](https://github.com/mo171/CodingAgent/blob/9190ba2/main.py#L13) | `class CLI` | Glue between the Agent and the TUI. |
| [15](https://github.com/mo171/CodingAgent/blob/9190ba2/main.py#L15) | `self.agent: Agent \| None = None` | Annotated instance attribute; set later inside `run_single`. |
| [19-22](https://github.com/mo171/CodingAgent/blob/9190ba2/main.py#L19-L22) | `run_single(message)` | One-shot mode: open an Agent with `async with`, process one message, close. |
| [24-47](https://github.com/mo171/CodingAgent/blob/9190ba2/main.py#L24-L47) | `_process_message(message)` | **Event router.** `TEXT_DELTA` → stream to screen; `AGENT_END` → close block, capture final text; `AGENT_ERROR` → print in red. |
| [28](https://github.com/mo171/CodingAgent/blob/9190ba2/main.py#L28) | `assistant_streaming` | Local flag so `begin_assistant()` is called only once, on the first delta. |
| [49-51](https://github.com/mo171/CodingAgent/blob/9190ba2/main.py#L49-L51) | `@click.command()`, `@click.argument("prompt", required=False)` | Click turns the function into a CLI. `prompt` is `None` if no argument is given. |
| [53-58](https://github.com/mo171/CodingAgent/blob/9190ba2/main.py#L53-L58) | `messages = [...]` | 💤 Dead code: left over from before the ContextManager existed. |
| [59-62](https://github.com/mo171/CodingAgent/blob/9190ba2/main.py#L59-L62) | `if prompt: asyncio.run(...)` | If there's no prompt, nothing happens (no interactive mode yet). |
| [66](https://github.com/mo171/CodingAgent/blob/9190ba2/main.py#L66) | `main()` | Called unconditionally at import time (no `if __name__ == "__main__":` guard). |

**Change impact**
- Add an `elif event.type == AgentEventType.AGENT_START:` branch to show a spinner or "thinking…".
- Remove `markup=False` in `TUI.stream_assistant_delta`: model output containing `[bold]` or `[/]` would be read as Rich markup (wrong colours or a `MarkupError`).
- Importing `main` from another module (for example a test) **runs the CLI**, because of line 66.
- ✅ [Line 39](https://github.com/mo171/CodingAgent/blob/9190ba2/main.py#L39) reads `event.data.get("response")`. It used to read `"content"`, a key `agent_end` never sets, so every run exited with code 1 (Bug 3).

---

## `agent/agent.py` (55 lines): the orchestrator

**Purpose:** own the conversation, call the LLM, translate stream events into agent events.

| Line | Symbol | Meaning |
|---|---|---|
| [1](https://github.com/mo171/CodingAgent/blob/9190ba2/agent/agent.py#L1) | `from __future__ import annotations` | Lets `-> Agent` be written inside the `Agent` class itself (a forward reference). |
| [6](https://github.com/mo171/CodingAgent/blob/9190ba2/agent/agent.py#L6) | duplicate `import AgentEvent` | Harmless duplicate of line 3. |
| [10-12](https://github.com/mo171/CodingAgent/blob/9190ba2/agent/agent.py#L10-L12) | `__init__` | Creates `LLMClient` + `ContextManager`. One agent = one conversation. |
| [14-25](https://github.com/mo171/CodingAgent/blob/9190ba2/agent/agent.py#L14-L25) | `run(message)` | Public API. **Async generator.** Bookends: `AGENT_START` … `AGENT_END`. Saves the user message to history first. |
| [22-23](https://github.com/mo171/CodingAgent/blob/9190ba2/agent/agent.py#L22-L23) | capture `final_response` | Watches the event stream it re-yields: an "observer" inside the pipe. |
| [28-47](https://github.com/mo171/CodingAgent/blob/9190ba2/agent/agent.py#L28-L47) | `_agentic_loop(message)` | Currently **one LLM call** (despite the name). Accumulates `response_text`, translates `TEXT_DELTA`/`ERROR`, saves the assistant reply, yields `TEXT_COMPLETE`. The `message` parameter is unused (it reads from the context manager instead). |
| [33](https://github.com/mo171/CodingAgent/blob/9190ba2/agent/agent.py#L33) | `chat_completion(self.context_manager.get_messages(), True)` | **The single point where context becomes a request.** |
| [44](https://github.com/mo171/CodingAgent/blob/9190ba2/agent/agent.py#L44) | `response_text or None` | Empty string becomes `None` (`"" or None` evaluates to `None`). |
| [49-55](https://github.com/mo171/CodingAgent/blob/9190ba2/agent/agent.py#L49-L55) | `__aenter__` / `__aexit__` | Async context manager: guarantees `client.close()` even if an exception happens. |

**Change impact**
- `MESSAGE_COMPLETE` events (with `usage` and `finish_reason`) are **ignored** here, so token usage never reaches the UI. To show usage: capture `event.usage` in `_agentic_loop` and pass it into `AgentEvent.agent_end(final_response, usage)`.
- Calling `chat_completion(..., False)` (non-streaming): `_non_stream_response` returns only a `MESSAGE_COMPLETE` (with `text_delta` set). The agent only handles `TEXT_DELTA`, so **the reply would be silently lost.**
- To make it a real agent: loop here until the model stops asking for tools ([06-interview-drills.md](06-interview-drills.md), Exercise 3).

---

## `agent/events.py` (67 lines): agent-level event types

| Line | Symbol | Meaning |
|---|---|---|
| [9-15](https://github.com/mo171/CodingAgent/blob/9190ba2/agent/events.py#L9-L15) | `AgentEventType(str, Enum)` | `AGENT_START/END/ERROR`, `TEXT_DELTA/COMPLETE`. The `str` mixin makes members compare equal to plain strings and serialise to JSON. |
| [17-20](https://github.com/mo171/CodingAgent/blob/9190ba2/agent/events.py#L17-L20) | `@dataclass AgentEvent` | `type` + `data: dict` (`field(default_factory=dict)` so each instance gets its own dict). |
| [22-29](https://github.com/mo171/CodingAgent/blob/9190ba2/agent/events.py#L22-L29) | `agent_start(message)` | data: `{"message"}` |
| [31-39](https://github.com/mo171/CodingAgent/blob/9190ba2/agent/events.py#L31-L39) | `agent_end(response, usage)` | data: `{"response", "usage"}`. `usage.__dict__` turns the dataclass into a plain dict. |
| [41-49](https://github.com/mo171/CodingAgent/blob/9190ba2/agent/events.py#L41-L49) | `agent_error(error, details)` | data: `{"error", "detials"}`. Note the typo in the key. |
| [51-58](https://github.com/mo171/CodingAgent/blob/9190ba2/agent/events.py#L51-L58) | `text_delta(content)` | data: `{"content"}` |
| [60-67](https://github.com/mo171/CodingAgent/blob/9190ba2/agent/events.py#L60-L67) | `text_complete(content)` | data: `{"content"}` |

**Pattern:** named constructors (`@classmethod` factories). Callers write
`AgentEvent.text_delta("hi")` instead of building the dict by hand, so the schema of each
event lives in **one place**.

**Weakness to mention:** `data: dict[str, Any]` is stringly-typed. A key typo (`"content"`
vs `"response"`) is not caught by any tool, and that's exactly what caused Bug 3 (now fixed). A stronger
design is one dataclass per event type, or a `TypedDict` per event.

**Change impact:** adding a new event type (for example `TOOL_CALL_START`) means:
(1) add an enum member, (2) add a factory classmethod, (3) yield it in `agent.py`,
(4) handle it in `main.py`.

---

## `client/response.py` (40 lines): transport-level types

| Line | Symbol | Meaning |
|---|---|---|
| [5-10](https://github.com/mo171/CodingAgent/blob/9190ba2/client/response.py#L5-L10) | `TextDelta` | Wraps one chunk of text. `__str__` returns the content, so `print(delta)` works. |
| [13-16](https://github.com/mo171/CodingAgent/blob/9190ba2/client/response.py#L13-L16) | `StreamEventType(str, Enum)` | `TEXT_DELTA`, `MESSAGE_COMPLETE`, `ERROR` |
| [18-31](https://github.com/mo171/CodingAgent/blob/9190ba2/client/response.py#L18-L31) | `TokenUsage` | `prompt_tokens`, `completion_tokens`, `total_tokens`, `cached_tokens` (all default 0). `__add__` lets you write `total = u1 + u2` to sum usage over a multi-turn loop. ✅ [Line 29](https://github.com/mo171/CodingAgent/blob/9190ba2/client/response.py#L29) had a `totaal_tokens` typo that made `+` raise `TypeError` (Bug 9). |
| [34-40](https://github.com/mo171/CodingAgent/blob/9190ba2/client/response.py#L34-L40) | `StreamEvent` | One "envelope" with optional fields: only the fields relevant to its `type` are filled. |

**Design note:** `StreamEvent` is a "fat event": one class with many optional fields.
`AgentEvent` uses a `data` dict instead. Both work. Be ready to compare them: the fat event
gives typed attributes and IDE autocomplete; the dict is flexible but unchecked.

---

## `client/llm_client.py` (159 lines): the API transport

| Line | Symbol | Meaning |
|---|---|---|
| [3](https://github.com/mo171/CodingAgent/blob/9190ba2/client/llm_client.py#L3) | `from openai import APIConnectionError, AsyncOpenAI, RateLimitError` | The async client plus the two errors worth retrying. |
| [8-10](https://github.com/mo171/CodingAgent/blob/9190ba2/client/llm_client.py#L8-L10) | `__init__` | `_client=None` (lazy), `_max_retries=3`. |
| [12-18](https://github.com/mo171/CodingAgent/blob/9190ba2/client/llm_client.py#L12-L18) | `get_client()` | **Lazy initialisation**: build the client only when first needed, then reuse it (connection pooling). |
| [20-23](https://github.com/mo171/CodingAgent/blob/9190ba2/client/llm_client.py#L20-L23) | `close()` | Closes the underlying `httpx.AsyncClient` and resets it to `None`. |
| [25-68](https://github.com/mo171/CodingAgent/blob/9190ba2/client/llm_client.py#L25-L68) | `chat_completion(messages, stream=True)` | Public API. Async generator of `StreamEvent`. Builds kwargs, retries, and yields an `ERROR` event instead of raising when retries run out. |
| [36](https://github.com/mo171/CodingAgent/blob/9190ba2/client/llm_client.py#L36) | `# "tools":` | 💤 Placeholder: this is where `[{"type":"function","function": tool.to_openai_schema()}]` will go. |
| [38](https://github.com/mo171/CodingAgent/blob/9190ba2/client/llm_client.py#L38) | `for attempt in range(self._max_retries + 1)` | Attempts 0,1,2,3 = 4 tries in total. |
| [51](https://github.com/mo171/CodingAgent/blob/9190ba2/client/llm_client.py#L51) | `wait_time = 2**attempt` | **Exponential backoff**: 1s, 2s, 4s. (No jitter: see the bugs file.) |
| [48](https://github.com/mo171/CodingAgent/blob/9190ba2/client/llm_client.py#L48) | `return` | In an async generator, a bare `return` ends the generator. Here it also breaks out of the retry loop on success. |
| [73-116](https://github.com/mo171/CodingAgent/blob/9190ba2/client/llm_client.py#L73-L116) | `_stream_response` | Iterates SSE chunks: reads `usage` if present, skips chunks with no `choices`, records `finish_reason`, yields text deltas, and finally yields one `MESSAGE_COMPLETE`. |
| [90-94](https://github.com/mo171/CodingAgent/blob/9190ba2/client/llm_client.py#L90-L94) | `cached_tokens` | Conditional expression guarding against `prompt_tokens_details` being `None`. Cached tokens = **prompt-cache hits** (cheaper and faster). |
| [97-98](https://github.com/mo171/CodingAgent/blob/9190ba2/client/llm_client.py#L97-L98) | `if not chunk.choices: continue` | The final usage chunk has an empty `choices` list, so without this, `choices[0]` would raise `IndexError`. |
| [122-150](https://github.com/mo171/CodingAgent/blob/9190ba2/client/llm_client.py#L122-L150) | `_non_stream_response` | One request, one response, packed into a single `MESSAGE_COMPLETE` event. |

**Change impact**
- Change `_max_retries` to change how long you keep trying under rate limits (total wait = 2⁰+…+2ⁿ⁻¹ seconds).
- Add `"stream_options": {"include_usage": True}` to kwargs: OpenAI itself only sends the usage chunk when you ask for it. Some compatible providers send it anyway.
- Add `"temperature": 0` to kwargs for more deterministic output; `"max_tokens"` to cap reply length.
- Any error other than `RateLimitError`/`APIConnectionError` (for example `AuthenticationError` 401, `BadRequestError` 400 for context too long, `InternalServerError` 500) is **not caught**. It propagates all the way to `asyncio.run` and prints a traceback.

---

## `context/manager.py` (67 lines): the context window

| Line | Symbol | Meaning |
|---|---|---|
| [9-21](https://github.com/mo171/CodingAgent/blob/9190ba2/context/manager.py#L9-L21) | `@dataclass MessageItem` | One history entry: `role`, `content`, `token_count`. `to_dict()` converts it to the API wire format and **drops empty content**. |
| [24-27](https://github.com/mo171/CodingAgent/blob/9190ba2/context/manager.py#L24-L27) | `ContextManager.__init__` | Builds the system prompt once, remembers the model name (for tokenizing), empty history. ✅ [Line 25](https://github.com/mo171/CodingAgent/blob/9190ba2/context/manager.py#L25) now passes `config.Config()`. It used to call `get_system_prompt()` with no arguments, which **crashed at startup** (Bug 1). |
| [29-39](https://github.com/mo171/CodingAgent/blob/9190ba2/context/manager.py#L29-L39) | `add_user_message` | Counts tokens **at insert time** and caches the count on the item (so you never re-tokenize history). |
| [41-51](https://github.com/mo171/CodingAgent/blob/9190ba2/context/manager.py#L41-L51) | `add_assistant_message` | Stores the reply with `role="assistant"`; accepts `str \| None` (`None` becomes `""`). ✅ It used to store `role="user"`, so the model saw its own replies as the user's (Bug 2). |
| [53-67](https://github.com/mo171/CodingAgent/blob/9190ba2/context/manager.py#L53-L67) | `get_messages()` | System message first, then every history item. **This list is literally everything the model knows.** |

**Change impact**
- Whatever you add to `get_messages()` (retrieved docs, file snippets, memory, reminders) changes model behaviour. This is the context-engineering control point.
- `token_count` is stored but never summed yet: it's the foundation for "trim/compact when over budget" (Exercise 6).

---

## `prompts/system.py` (331 lines): the system prompt

| Line | Function | Produces |
|---|---|---|
| [6-38](https://github.com/mo171/CodingAgent/blob/9190ba2/prompts/system.py#L6-L38) | `get_system_prompt(config, user_memory=None, tools=None)` | Assembles sections into one string joined by blank lines. Conditional sections: tools, developer instructions, user instructions, memory. |
| [41](https://github.com/mo171/CodingAgent/blob/9190ba2/prompts/system.py#L41) | `_get_identity_section` | Who the agent is and what it can do. |
| [56](https://github.com/mo171/CodingAgent/blob/9190ba2/prompts/system.py#L56) | `_get_environment_section(config)` | **Dynamic grounding**: date, OS, cwd, shell. |
| [71](https://github.com/mo171/CodingAgent/blob/9190ba2/prompts/system.py#L71) | `_get_shell_info` | Platform switch on `sys.platform` (`darwin` / `win32` / else). |
| [84](https://github.com/mo171/CodingAgent/blob/9190ba2/prompts/system.py#L84) | `_get_agents_md_section` | Explains the AGENTS.md convention (repo-level instructions, scoping, precedence). |
| [100](https://github.com/mo171/CodingAgent/blob/9190ba2/prompts/system.py#L100) | `_get_security_section` | Secrets, path safety, **prompt-injection defense**, approvals. |
| [117](https://github.com/mo171/CodingAgent/blob/9190ba2/prompts/system.py#L117) | `_get_operational_section` | Tone, workflow (Understand → Plan → Implement → Verify), tool usage, error recovery, coding rules. |
| [196](https://github.com/mo171/CodingAgent/blob/9190ba2/prompts/system.py#L196) / [206](https://github.com/mo171/CodingAgent/blob/9190ba2/prompts/system.py#L206) / [214](https://github.com/mo171/CodingAgent/blob/9190ba2/prompts/system.py#L214) | developer / user / memory sections | Wrap externally provided text with a heading and a framing sentence. |
| [225-286](https://github.com/mo171/CodingAgent/blob/9190ba2/prompts/system.py#L225-L286) | `_get_tool_guidelines_section(tools)` | Lists tools (descriptions cut to 100 chars), splits out `subagent_*` tools, adds best practices. |
| [289](https://github.com/mo171/CodingAgent/blob/9190ba2/prompts/system.py#L289) | `get_compression_prompt()` | 💤 Asks the model to write a structured hand-off summary when the context is full. |
| [318](https://github.com/mo171/CodingAgent/blob/9190ba2/prompts/system.py#L318) | `create_loop_breaker_prompt(desc)` | 💤 Injected when the agent repeats itself. |

**Python note:** lines 3–4 (the imports of `Config` and `Tool`) are commented out, yet the
annotations `config: Config` and `tools: list[Tool]` don't crash at import. That's because
the venv is **Python 3.14**, where annotations are evaluated lazily (PEP 649). Accessing
`get_system_prompt.__annotations__` *does* raise `NameError: name 'Config' is not defined`
(verified). On Python ≤3.13 without `from __future__ import annotations`, importing this
file would crash.

**Change impact:** this file has the biggest effect on behaviour per character changed.
Change the tone rules → reply style changes. Remove the security section → more willing to
follow injected instructions. Reorder sections → shifts emphasis (models weight the start and
end of the prompt most).

---

## `tools/base.py` (145 lines): the tool abstraction

| Line | Symbol | Meaning |
|---|---|---|
| [10-16](https://github.com/mo171/CodingAgent/blob/9190ba2/tools/base.py#L10-L16) | `ToolKind(str, Enum)` | `READ`, `WRITE`, `SHELL`, `NETWORK`, `MEMORY`, `MCP`. Used for permissions and UI colours (`tool.read` etc. in the theme). The trailing commas make the raw values tuples (`("read",)`), but the `str` mixin unpacks them into `str("read")`, so `.value == "read"` still holds (verified). It works by accident. Remove the commas. |
| [19-50](https://github.com/mo171/CodingAgent/blob/9190ba2/tools/base.py#L19-L50) | `@dataclass ToolResult` | `success`, `output`, `error`, `metadata`. Factories: `error_result(error, output="")`, `success_result(output, **kwargs)`, plus a `truncated: bool = False` field. ✅ The factory used to be misspelled `sucess_result` and `truncated` didn't exist (Bugs 5, 6). |
| [53-56](https://github.com/mo171/CodingAgent/blob/9190ba2/tools/base.py#L53-L56) | `ToolInvocation` | `params` (parsed JSON args from the model) + `cwd` (where relative paths resolve). |
| [59-63](https://github.com/mo171/CodingAgent/blob/9190ba2/tools/base.py#L59-L63) | `ToolConfirmation` | What to show the user before a risky action: `tool_name`, `params`, `description`. |
| [65-68](https://github.com/mo171/CodingAgent/blob/9190ba2/tools/base.py#L65-L68) | `class Tool(abc.ABC)` | Class attributes `name`, `description`, `kind` that subclasses override. |
| [73-75](https://github.com/mo171/CodingAgent/blob/9190ba2/tools/base.py#L73-L75) | `schema` property | Base raises `NotImplementedError`. `ReadFileTool` overrides it with a **plain class attribute** (`schema = ReadFileParams`), which shadows the property. |
| [78-80](https://github.com/mo171/CodingAgent/blob/9190ba2/tools/base.py#L78-L80) | `@abc.abstractmethod execute` | Must be implemented. `Tool()` raises `TypeError: Can't instantiate abstract class` (verified). |
| [82-98](https://github.com/mo171/CodingAgent/blob/9190ba2/tools/base.py#L82-L98) | `validate_params(params)` | Returns a list of human-readable errors (to send back to the model). Builds `schema(**params)` so Pydantic checks the tool's real fields. ✅ Line 86 used to build `BaseModel(**params)`, which errored on every input (Bug 7). |
| [100-106](https://github.com/mo171/CodingAgent/blob/9190ba2/tools/base.py#L100-L106) | `is_mutating(params)` | True for WRITE/SHELL/NETWORK/MEMORY. Takes `params` so a subclass can decide per call (for example, `shell` with `ls` is safe). |
| [108-116](https://github.com/mo171/CodingAgent/blob/9190ba2/tools/base.py#L108-L116) | `get_confirmation(invocation)` | Returns `None` for safe tools, or a `ToolConfirmation`. The return annotation says `ToolInvocation \| None`, which is wrong; it should be `ToolConfirmation \| None`. |
| [118-146](https://github.com/mo171/CodingAgent/blob/9190ba2/tools/base.py#L118-L146) | `to_openai_schema()` | Pydantic model → JSON Schema → `{"name","description","parameters":{type,properties,required}}`. Also accepts a raw dict schema (useful for MCP tools, which arrive as JSON). |

**Verified output of `ReadFileTool().to_openai_schema()`:**
```json
{"name": "read_file",
 "description": "Read the contents of a text file. ...",
 "parameters": {"type": "object",
   "properties": {
     "path":   {"type": "string", "description": "Path to the file to read ...", "title": "Path"},
     "offset": {"type": "integer", "default": 1, "minimum": 1, ...},
     "limit":  {"anyOf": [{"type": "integer", "minimum": 1}, {"type": "null"}], "default": null, ...}},
   "required": ["path"]}}
```
Notice how `Field(..., ge=1)` became `"minimum": 1`, `...` (Ellipsis) made `path` required,
and `int | None` became `anyOf [integer, null]`. **Pydantic writes the JSON schema for you.**

---

## `tools/builtin/read_file.py` (132 lines): the first tool

| Line | Symbol | Meaning |
|---|---|---|
| [8-25](https://github.com/mo171/CodingAgent/blob/9190ba2/tools/builtin/read_file.py#L8-L25) | `ReadFileParams(BaseModel)` | `path` (required), `offset` (1-based, ≥1, default 1), `limit` (optional, ≥1). The `description=` strings are what the **model reads** to learn how to call the tool. |
| [29-37](https://github.com/mo171/CodingAgent/blob/9190ba2/tools/builtin/read_file.py#L29-L37) | `name`, `description`, `kind`, `schema` | Class attributes that override `Tool`'s. |
| [39](https://github.com/mo171/CodingAgent/blob/9190ba2/tools/builtin/read_file.py#L39) | `MAX_FILE_SIZE = 10 MB` | Refuse huge files before reading them into memory. |
| [40](https://github.com/mo171/CodingAgent/blob/9190ba2/tools/builtin/read_file.py#L40) | `MAX_OUTPUT_TOKENS = 25000` | **Context budget** for one tool result. |
| [43](https://github.com/mo171/CodingAgent/blob/9190ba2/tools/builtin/read_file.py#L43) | `ReadFileParams(**invocation.params)` | Validate and coerce the model's JSON args (raises `ValidationError` if bad). |
| [44](https://github.com/mo171/CodingAgent/blob/9190ba2/tools/builtin/read_file.py#L44) | `resolve_path(cwd, path)` | Relative paths resolve against the agent's cwd. |
| [46-68](https://github.com/mo171/CodingAgent/blob/9190ba2/tools/builtin/read_file.py#L46-L68) | guard clauses | Not found → not a file → too big → binary. Each returns a clear error **the model can act on**. |
| [70-74](https://github.com/mo171/CodingAgent/blob/9190ba2/tools/builtin/read_file.py#L70-L74) | nested try | Try UTF-8, fall back to latin-1 (latin-1 decodes any byte sequence, so it never fails). |
| [87-94](https://github.com/mo171/CodingAgent/blob/9190ba2/tools/builtin/read_file.py#L87-L94) | pagination | Convert the 1-based `offset` to a 0-based index; clamp `end_idx`; slice. |
| [97-98](https://github.com/mo171/CodingAgent/blob/9190ba2/tools/builtin/read_file.py#L97-L98) | `f"{i:6}\|{line}"` | Right-aligned 6-wide line numbers, so the model can cite lines and target edits. The TUI parses this exact format back ([ui/tui.py:201](https://github.com/mo171/CodingAgent/blob/9190ba2/ui/tui.py#L201)). |
| [101-110](https://github.com/mo171/CodingAgent/blob/9190ba2/tools/builtin/read_file.py#L101-L110) | token cap | Count tokens; truncate if over budget, passing `model=` and `max_tokens=` by keyword. ✅ The arguments used to be in the wrong positions (Bug 8). |
| [112-120](https://github.com/mo171/CodingAgent/blob/9190ba2/tools/builtin/read_file.py#L112-L120) | header | `"Showing lines X-Y of Z"` tells the model **there's more**, so it knows to page. |
| [122-131](https://github.com/mo171/CodingAgent/blob/9190ba2/tools/builtin/read_file.py#L122-L131) | result | `metadata` (path, total, shown range) is for the **UI**, not the model; `truncated=` sets the `ToolResult` flag the TUI shows as a warning. |

**Contract between files:** `read_file` output format ⇄ `TUI._extract_read_file_code` regex ⇄
`metadata` keys (`path`, `shown_start`, `shown_end`, `total_lines`) read in
`TUI.tool_call_complete`. Change one side and you must change the other.

---

## `utils/text.py` (78 lines): tokens

| Line | Function | Meaning |
|---|---|---|
| [4-10](https://github.com/mo171/CodingAgent/blob/9190ba2/utils/text.py#L4-L10) | `get_tokenizer(model)` | Returns the bound method `encoding.encode` (a function as a value). Falls back to `cl100k_base` (the GPT-4 / GPT-3.5 encoding) for unknown models. |
| [13-19](https://github.com/mo171/CodingAgent/blob/9190ba2/utils/text.py#L13-L19) | `count_tokens(text, model="gpt-4")` | `len(encode(text))`. The `if tokenizer:` check is always true, so `estimate_tokens` is never reached. |
| [22-23](https://github.com/mo171/CodingAgent/blob/9190ba2/utils/text.py#L22-L23) | `estimate_tokens` | Rule of thumb: about 4 characters per token in English. |
| [26-46](https://github.com/mo171/CodingAgent/blob/9190ba2/utils/text.py#L26-L46) | `truncate_text(text, model, max_tokens, suffix, preserve_lines)` | Leaves room for the suffix; prefers whole lines. |
| [49-65](https://github.com/mo171/CodingAgent/blob/9190ba2/utils/text.py#L49-L65) | `_truncate_by_lines` | Greedy: add lines until the budget is hit. Falls back to chars if even the first line is too long. |
| [68-79](https://github.com/mo171/CodingAgent/blob/9190ba2/utils/text.py#L68-L79) | `_truncate_by_chars` | **Binary search** for the longest prefix that fits: O(log n) tokenizer calls instead of O(n). |

---

## `utils/paths.py` (16 lines)

| Line | Function | Meaning |
|---|---|---|
| [4-9](https://github.com/mo171/CodingAgent/blob/9190ba2/utils/paths.py#L4-L9) | `resolve_path(base, path)` | Absolute → `.resolve()`; relative → `base.resolve() / path`. ⚠️ The relative branch doesn't `.resolve()` the joined result, so `../../etc/passwd` is **not normalised or checked**. No workspace sandboxing yet. |
| [11-17](https://github.com/mo171/CodingAgent/blob/9190ba2/utils/paths.py#L11-L17) | `is_binary_file(path)` | Read the first 8 KB; a NUL byte means binary (the same heuristic git uses). ✅ It now checks `b"\x00"`. It used to compare the `str` `"\x00"` against `bytes`, which raised `TypeError` (Bug 4). |

---

## `ui/tui.py` (593 lines): the terminal UI

Most of this file is 💤 prepared for tools that don't exist yet. **Used today:**
`get_console`, `TUI.__init__`, `begin_assistant`, `stream_assistant_delta`, `end_assistant`.

| Line | Symbol | Meaning |
|---|---|---|
| [21-46](https://github.com/mo171/CodingAgent/blob/9190ba2/ui/tui.py#L21-L46) | `AGENT_THEME` | Named styles (`"error"`, `"tool.read"`, …). Code says `style="error"` and the theme decides the colour. `tool.<kind>` names match `ToolKind` values, so `f"tool.{tool_kind}"` picks the border colour. |
| [48-56](https://github.com/mo171/CodingAgent/blob/9190ba2/ui/tui.py#L48-L56) | `_console` + `get_console()` | **Module-level singleton** via `global`. |
| [60-71](https://github.com/mo171/CodingAgent/blob/9190ba2/ui/tui.py#L60-L71) | `TUI.__init__` | Uses `getattr(config, "cwd", Path.cwd())` so any object with attributes (or `None`) works: duck typing. |
| [86-97](https://github.com/mo171/CodingAgent/blob/9190ba2/ui/tui.py#L86-L97) | `begin/stream/end_assistant` | Rule header, then `print(content, end="", markup=False)` per delta, then a newline. |
| [99-124](https://github.com/mo171/CodingAgent/blob/9190ba2/ui/tui.py#L99-L124) | `_ordered_args` | Show important args first (`path` before `content`); the remaining keys come from a set difference on `dict.keys()`, so their order is arbitrary. |
| [126-143](https://github.com/mo171/CodingAgent/blob/9190ba2/ui/tui.py#L126-L143) | `_render_args_table` | Long content args become a summary like `<12 lines • 340 bytes>`, so a file write doesn't flood the screen. |
| [145-186](https://github.com/mo171/CodingAgent/blob/9190ba2/ui/tui.py#L145-L186) | `tool_call_start` | "Running" panel; remembers args by `call_id` for the completion panel. |
| [188-212](https://github.com/mo171/CodingAgent/blob/9190ba2/ui/tui.py#L188-L212) | `_extract_read_file_code` | Regex-parses `"   12\|code"` lines back into `(start_line, code)` for syntax highlighting. |
| [214-245](https://github.com/mo171/CodingAgent/blob/9190ba2/ui/tui.py#L214-L245) | `_guess_language` | Extension → Pygments lexer name (a dict lookup with a default). |
| [260-528](https://github.com/mo171/CodingAgent/blob/9190ba2/ui/tui.py#L260-L528) | `tool_call_complete` | One big `if/elif` per tool name, each building `blocks` for a `Panel(Group(*blocks))`. ⚠️ Line 293 unpacks a function that can return `None`, which would raise `TypeError`. |
| [530-566](https://github.com/mo171/CodingAgent/blob/9190ba2/ui/tui.py#L530-L566) | `handle_confirmation` | Approval panel + `Prompt.ask(choices=[...], default="n")`. It reads `confirmation.command` and `.diff`, which `ToolConfirmation` doesn't define yet. |
| [568-594](https://github.com/mo171/CodingAgent/blob/9190ba2/ui/tui.py#L568-L594) | `show_help` | Lists planned slash commands (`/clear`, `/model`, `/checkpoint`, …): a roadmap. |

**Refactor idea to mention:** `tool_call_complete` is a long `if/elif` chain keyed on tool
name. A cleaner design is a dict of renderer functions (`RENDERERS = {"shell": render_shell, ...}`),
or a `render_result()` method on each `Tool` class (polymorphism).

---

## `tests/test_llm_client.py` (52 lines)

| Line | Symbol | Meaning |
|---|---|---|
| [9-22](https://github.com/mo171/CodingAgent/blob/9190ba2/tests/test_llm_client.py#L9-L22) | `FakeStream` | Implements `__aiter__`, returning an inner async generator, so `async for chunk in FakeStream()` works. It yields one usage-only chunk with `choices=[]`. |
| [25-27](https://github.com/mo171/CodingAgent/blob/9190ba2/tests/test_llm_client.py#L25-L27) | `FakeCompletions.create` | Async method returning the fake stream. Same shape as `client.chat.completions.create`. |
| [32-34](https://github.com/mo171/CodingAgent/blob/9190ba2/tests/test_llm_client.py#L32-L34) | `SimpleNamespace(chat=SimpleNamespace(completions=...))` | Builds a fake object graph with dot access, without a mocking library. |
| [37-40](https://github.com/mo171/CodingAgent/blob/9190ba2/tests/test_llm_client.py#L37-L40) | `[event async for event in ...]` | **Async list comprehension.** |
| [42](https://github.com/mo171/CodingAgent/blob/9190ba2/tests/test_llm_client.py#L42) | `asyncio.run(...)` | Runs the coroutine from a synchronous unittest method. |

✅ Line 6 imports `StreamEventType`. It used to import the old name `EventType`, so the test
couldn't even load (Bug 10). Run it from the repo root with `python -m unittest tests.test_llm_client`.

---

## `.gitignore`

`.env` and `__pycache__`. But `__pycache__/config.cpython-314.pyc` was committed in
`a5ac6cd` *before* the ignore rule existed, so git still tracks it. Remove it with
`git rm --cached -r __pycache__`.
