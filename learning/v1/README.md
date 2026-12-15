# Learning Notes: Building a Coding Agent From Scratch

These notes use **your own codebase** as the textbook. Every concept points to the exact
file and line where it lives, so in an interview you can say *"that's in
`client/llm_client.py`, line 38: the retry loop"* without hesitating.

> Snapshot: written against commit `dca5703` ("Merge tools into main"), 8 Dec 2026.
> If you change the code, line numbers will drift: re-check them before an interview.

---

## Study order

| # | File | What you'll get out of it | Time |
|---|------|---------------------------|------|
| 1 | [01-architecture-and-flow.md](01-architecture-and-flow.md) | The big picture: layers, and one request traced line by line | 30 min |
| 2 | [02-file-by-file-map.md](02-file-by-file-map.md) | Every file, every class, every function: what it does and what depends on it | 1–2 h |
| 3 | [03-python-advanced-syntax.md](03-python-advanced-syntax.md) | Every Python feature the repo uses, taught with the repo's own code | 2 h |
| 4 | [04-genai-and-context-engineering.md](04-genai-and-context-engineering.md) | LLM APIs, streaming, tokens, tool calling, agent loops, context engineering | 2 h |
| 5 | [05-bugs-and-gaps.md](05-bugs-and-gaps.md) | Verified bugs (with proof) and how to fix each one | 45 min |
| 6 | [06-interview-drills.md](06-interview-drills.md) | "Where is X?", "What if I change Y?", and live-coding feature exercises | ongoing |

**Method that works:** read a section, close the notes, open the source file, and explain
each line out loud. Then do the drills in file 06 *without looking*.

---

## The 60-second elevator pitch (memorise this)

> "It's a terminal coding agent, like a small Claude Code, written in async Python.
> `main.py` is a Click CLI that starts an `Agent`. The agent owns two things: an
> `LLMClient` that talks to any OpenAI-compatible API with streaming and
> exponential-backoff retries, and a `ContextManager` that builds the message list
> (a modular system prompt, then the conversation history with per-message token counts).
> The agent doesn't print anything. It **yields typed events** (`AgentEvent`) from an
> async generator, and the CLI turns those events into Rich terminal output through a `TUI`
> class. That keeps the brain and the UI decoupled. I've built the tool layer: an
> abstract `Tool` base class with Pydantic parameter schemas that auto-convert to
> OpenAI function-calling JSON schema, plus a `read_file` tool with token-budgeted,
> paginated output. The next step is wiring tools into a real multi-turn agentic loop."

---

## One-page cheat sheet

```
main.py                CLI entry (click) -> CLI._process_message consumes AgentEvents -> TUI
agent/agent.py         Agent: run() wraps _agentic_loop(); async context manager closes client
agent/events.py        AgentEventType (str Enum) + AgentEvent dataclass with @classmethod factories
client/llm_client.py   LLMClient: lazy AsyncOpenAI, retries (2**attempt), stream vs non-stream
client/response.py     Wire-level types: TextDelta, StreamEventType, TokenUsage, StreamEvent
context/manager.py     MessageItem + ContextManager: system prompt + history -> list[dict]
prompts/system.py      get_system_prompt(): assembled from sections; compression + loop-breaker prompts
tools/base.py          ToolKind, ToolResult, ToolInvocation, ToolConfirmation, abstract Tool
tools/builtin/read_file.py   ReadFileParams (pydantic) + ReadFileTool (paginated, token-capped)
utils/text.py          tiktoken count_tokens, truncate_text (by lines / binary search by chars)
utils/paths.py         resolve_path, is_binary_file (null-byte sniff)
ui/tui.py              Rich theme, singleton console, streaming output, tool panels, approval prompt
config.py              .env -> API_KEY, BASE_URL, MODEL
tests/test_llm_client.py  unittest with SimpleNamespace fakes for the OpenAI stream
```

**Two event layers (a common interview question):**
- `StreamEvent` (client layer): *what the API sent*. Types: `TEXT_DELTA`, `MESSAGE_COMPLETE`, `ERROR`.
- `AgentEvent` (agent layer): *what the agent is doing*. Types: `AGENT_START`, `TEXT_DELTA`,
  `TEXT_COMPLETE`, `AGENT_ERROR`, `AGENT_END`.
- The agent translates the first kind into the second. The UI only knows about `AgentEvent`.

**Current status, in plain words:** `python main.py "hi"` works end to end again: it streams
the reply and exits with code 0. The ten bugs that broke startup and the tool layer were fixed on
8 Dec 2026 ([05-bugs-and-gaps.md](05-bugs-and-gaps.md) keeps the before/after story). The tool
layer works on its own (`read_file` validates, paginates, truncates) but is **not connected to the
agent loop yet**. [06-interview-drills.md](06-interview-drills.md)
Exercise 3 shows the full tool-calling loop, also tested against a fake API stream.
