# 01 · Architecture & Request Flow

## 1. The layers

Think of the project as five layers. Each layer only talks to the one directly below it.

```
┌──────────────────────────────────────────────────────────────┐
│  PRESENTATION      main.py (CLI)  +  ui/tui.py (TUI)         │  knows: AgentEvent
├──────────────────────────────────────────────────────────────┤
│  ORCHESTRATION     agent/agent.py (Agent)                    │  knows: StreamEvent → AgentEvent
│                    agent/events.py (AgentEvent)              │
├──────────────────────────────────────────────────────────────┤
│  CONTEXT           context/manager.py (ContextManager)       │  knows: messages, tokens
│                    prompts/system.py (system prompt)         │
├──────────────────────────────────────────────────────────────┤
│  CAPABILITIES      tools/base.py, tools/builtin/read_file.py │  knows: params, results
│                    (written, NOT yet wired into the Agent)   │
├──────────────────────────────────────────────────────────────┤
│  TRANSPORT         client/llm_client.py, client/response.py  │  knows: HTTP / SSE / OpenAI SDK
├──────────────────────────────────────────────────────────────┤
│  SUPPORT           config.py, utils/text.py, utils/paths.py  │
└──────────────────────────────────────────────────────────────┘
```

**Why it's built this way (say this in interviews):**
1. **The UI is swappable.** The agent never calls `print`. It yields events. You could put a
   web UI, a VS Code extension or a test harness on top without touching `agent.py`.
2. **The provider is swappable.** Only `llm_client.py` imports `openai`. Switch providers
   by changing `BASE_URL` / `MODEL` in `.env` (any OpenAI-compatible endpoint works), or
   rewrite one file.
3. **Context is its own concern.** What the model *sees* (`ContextManager`) is separate from
   how you *talk* to the model (`LLMClient`). That's the core idea of context engineering.

---

## 2. Dependency graph (who imports whom)

```
main.py
 ├── ui/tui.py                (TUI, get_console)
 ├── agent/agent.py           (Agent)
 │    ├── client/llm_client.py (LLMClient)
 │    │    ├── client/response.py
 │    │    └── config.py ──── .env
 │    ├── client/response.py   (StreamEventType)
 │    ├── agent/events.py      (AgentEvent, AgentEventType)
 │    │    └── client/response.py (TokenUsage)
 │    └── context/manager.py   (ContextManager)
 │         ├── config.py       (config.MODEL)
 │         ├── prompts/system.py (get_system_prompt)
 │         └── utils/text.py   (count_tokens) ── tiktoken
 ├── agent/events.py          (AgentEventType)
 └── client/llm_client.py     (imported but unused in main.py)

tools/builtin/read_file.py   (nothing imports this yet)
 ├── tools/base.py ── pydantic
 ├── utils/paths.py
 └── utils/text.py
```

There are no circular imports. `client/response.py` is the leaf that everything shares.

---

## 3. One request, traced line by line

Command: `python main.py "explain recursion"`

> Until 8 Dec 2026 this crashed at step 5b (see [05-bugs-and-gaps.md](05-bugs-and-gaps.md), Bug 1).
> With that fixed, the trace below is exactly what runs.

### Phase A: startup
| Step | Where | What happens |
|---|---|---|
| 1 | [main.py:66](https://github.com/mo171/CodingAgent/blob/9190ba2/main.py#L66) | `main()` is called at module level. Click parses `sys.argv`. |
| 2 | [main.py:49-51](https://github.com/mo171/CodingAgent/blob/9190ba2/main.py#L49-L51) | `@click.command` + `@click.argument("prompt", required=False)` puts `"explain recursion"` into `prompt`. |
| 3 | [main.py:52](https://github.com/mo171/CodingAgent/blob/9190ba2/main.py#L52) | `CLI()` creates a `TUI()` ([ui/tui.py:59](https://github.com/mo171/CodingAgent/blob/9190ba2/ui/tui.py#L59)), which grabs the singleton Rich `Console`. |
| 4 | [main.py:60](https://github.com/mo171/CodingAgent/blob/9190ba2/main.py#L60) | `asyncio.run(cli.run_single(prompt))` starts the event loop. Everything below runs inside it. |
| 5 | [main.py:20](https://github.com/mo171/CodingAgent/blob/9190ba2/main.py#L20) | `async with Agent() as agent:` calls `Agent.__init__` ([agent/agent.py:10](https://github.com/mo171/CodingAgent/blob/9190ba2/agent/agent.py#L10)). |
| 5a | [agent/agent.py:11](https://github.com/mo171/CodingAgent/blob/9190ba2/agent/agent.py#L11) | `LLMClient()` stores `_client = None`. **No network yet** (lazy init). |
| 5b | [agent/agent.py:12](https://github.com/mo171/CodingAgent/blob/9190ba2/agent/agent.py#L12) | `ContextManager()` builds the system prompt once, from a `config.Config()` ([context/manager.py:25](https://github.com/mo171/CodingAgent/blob/9190ba2/context/manager.py#L25)), and starts an empty `_messages` list. |
| 5c | [agent/agent.py:49](https://github.com/mo171/CodingAgent/blob/9190ba2/agent/agent.py#L49) | `__aenter__` returns `self`, which becomes `agent`. |

### Phase B: the agent runs
| Step | Where | What happens |
|---|---|---|
| 6 | [main.py:31](https://github.com/mo171/CodingAgent/blob/9190ba2/main.py#L31) | `async for event in self.agent.run(message)` pulls events one by one. |
| 7 | [agent/agent.py:15](https://github.com/mo171/CodingAgent/blob/9190ba2/agent/agent.py#L15) | Yields `AgentEvent.agent_start(message)`. The CLI ignores it (no branch for it). |
| 8 | [agent/agent.py:16](https://github.com/mo171/CodingAgent/blob/9190ba2/agent/agent.py#L16) | `add_user_message` wraps the text in a `MessageItem(role="user", token_count=…)`. |
| 9 | [agent/agent.py:19](https://github.com/mo171/CodingAgent/blob/9190ba2/agent/agent.py#L19) | Delegates to `_agentic_loop` and re-yields every event. |
| 10 | [agent/agent.py:33](https://github.com/mo171/CodingAgent/blob/9190ba2/agent/agent.py#L33) | `self.context_manager.get_messages()` returns `[{"role":"system",…}, {"role":"user",…}]` and passes it to `client.chat_completion(…, True)`. |

### Phase C: the transport
| Step | Where | What happens |
|---|---|---|
| 11 | [client/llm_client.py:30](https://github.com/mo171/CodingAgent/blob/9190ba2/client/llm_client.py#L30) | `get_client()` creates the `AsyncOpenAI` client on first use. |
| 12 | [client/llm_client.py:32-37](https://github.com/mo171/CodingAgent/blob/9190ba2/client/llm_client.py#L32-L37) | Builds `kwargs = {model, messages, stream}`. |
| 13 | [client/llm_client.py:38](https://github.com/mo171/CodingAgent/blob/9190ba2/client/llm_client.py#L38) | Retry loop: up to 4 attempts (`range(3 + 1)`). |
| 14 | [client/llm_client.py:78](https://github.com/mo171/CodingAgent/blob/9190ba2/client/llm_client.py#L78) | `await client.chat.completions.create(**kwargs)` opens an HTTP stream (Server-Sent Events). |
| 15 | [client/llm_client.py:83](https://github.com/mo171/CodingAgent/blob/9190ba2/client/llm_client.py#L83) | `async for chunk in response`: each chunk is one SSE `data:` line, already parsed. |
| 16 | [client/llm_client.py:106-110](https://github.com/mo171/CodingAgent/blob/9190ba2/client/llm_client.py#L106-L110) | When `delta.content` has text, yields `StreamEvent(TEXT_DELTA, TextDelta("Recur"))`. |
| 17 | [client/llm_client.py:112-116](https://github.com/mo171/CodingAgent/blob/9190ba2/client/llm_client.py#L112-L116) | After the stream ends, yields `StreamEvent(MESSAGE_COMPLETE, finish_reason, usage)`. |
| 18 | [client/llm_client.py:48](https://github.com/mo171/CodingAgent/blob/9190ba2/client/llm_client.py#L48) | `return` exits the retry loop because it succeeded. |

### Phase D: back up the stack
| Step | Where | What happens |
|---|---|---|
| 19 | [agent/agent.py:34-38](https://github.com/mo171/CodingAgent/blob/9190ba2/agent/agent.py#L34-L38) | For each `TEXT_DELTA`, appends to `response_text` and yields `AgentEvent.text_delta(content)`. |
| 20 | [main.py:32-37](https://github.com/mo171/CodingAgent/blob/9190ba2/main.py#L32-L37) | On the first delta, `tui.begin_assistant()` draws a `── Assistant ──` rule. Every delta: `tui.stream_assistant_delta(content)` prints with `end=""`, so text appears token by token. |
| 21 | [agent/agent.py:43-45](https://github.com/mo171/CodingAgent/blob/9190ba2/agent/agent.py#L43-L45) | When the stream finishes, the full reply is saved into the context (history). |
| 22 | [agent/agent.py:46-47](https://github.com/mo171/CodingAgent/blob/9190ba2/agent/agent.py#L46-L47) | Yields `TEXT_COMPLETE` with the whole text. |
| 23 | [agent/agent.py:22-23](https://github.com/mo171/CodingAgent/blob/9190ba2/agent/agent.py#L22-L23) | `run()` notices `TEXT_COMPLETE` and remembers `final_response`. |
| 24 | [agent/agent.py:25](https://github.com/mo171/CodingAgent/blob/9190ba2/agent/agent.py#L25) | Yields `AGENT_END` with `data={"response": …, "usage": None}`. |
| 25 | [main.py:38-42](https://github.com/mo171/CodingAgent/blob/9190ba2/main.py#L38-L42) | CLI reads `data["response"]` as the final text and closes the assistant block. (It used to read `"content"`, which made every run exit with code 1: Bug 3.) |
| 26 | [agent/agent.py:52-55](https://github.com/mo171/CodingAgent/blob/9190ba2/agent/agent.py#L52-L55) | Leaving `async with` calls `__aexit__`, which awaits `client.close()` to close the HTTP connection pool. |
| 27 | [main.py:61-62](https://github.com/mo171/CodingAgent/blob/9190ba2/main.py#L61-L62) | If the result is `None`, `sys.exit(1)`. |

### The same flow as a sequence diagram
```
User      main.py/CLI        Agent              ContextManager     LLMClient          API
 │  argv ─▶│                   │                     │                 │                │
 │         │── Agent() ───────▶│── ContextManager() ▶│ build sys prompt│                │
 │         │── run(msg) ──────▶│── add_user_message ▶│                 │                │
 │         │◀─ AGENT_START ────│                     │                 │                │
 │         │                   │── get_messages() ──▶│                 │                │
 │         │                   │◀── list[dict] ──────│                 │                │
 │         │                   │── chat_completion(messages) ─────────▶│── POST stream ▶│
 │         │                   │                     │                 │◀── SSE chunk ──│
 │         │                   │◀──── StreamEvent(TEXT_DELTA) ─────────│                │
 │◀─ print │◀─ TEXT_DELTA ─────│   (repeats for every chunk)           │                │
 │         │                   │◀──── StreamEvent(MESSAGE_COMPLETE) ───│◀── [DONE] ─────│
 │         │                   │── add_assistant_message ─▶│           │                │
 │         │◀─ TEXT_COMPLETE ──│                     │                 │                │
 │         │◀─ AGENT_END ──────│                     │                 │                │
 │         │── __aexit__ ─────▶│── client.close() ───────────────────▶│                │
```

---

## 4. The key design pattern: generators all the way down

Three async generators are chained together, like Unix pipes:

```
LLMClient._stream_response()   yields StreamEvent     (raw API chunks)
        ▼
LLMClient.chat_completion()    yields StreamEvent     (adds retry + error wrapping)
        ▼
Agent._agentic_loop()          yields AgentEvent      (translates, accumulates text)
        ▼
Agent.run()                    yields AgentEvent      (adds start/end bookends)
        ▼
CLI._process_message()         consumes → TUI         (renders)
```

**Why generators?** Each token reaches the screen as soon as it arrives (low latency), and
no layer needs to know who is consuming it. The consumer pulls, so this is **lazy and
back-pressured**: if the UI is slow, the generators simply wait at `yield`.

---

## 5. Where state lives

| State | Lives in | Lifetime |
|---|---|---|
| API key, base URL, model | `config.py` module globals (from `.env`) | Process |
| HTTP connection pool | `LLMClient._client` | One `Agent` (closed in `__aexit__`) |
| Conversation history | `ContextManager._messages` | One `Agent`. Because `run_single` makes a **new Agent per run, there is no memory between CLI invocations.** |
| System prompt | `ContextManager._system_prompt` | Built once per Agent |
| Rich console | `ui/tui.py` module-global `_console` | Process (singleton) |
| Streaming flag | `CLI._process_message` local `assistant_streaming` | One message |

---

## 6. How the project evolved (from `git log`)

Being able to tell this story in an interview shows you built it step by step:

| Date | Commit | Milestone |
|---|---|---|
| 30 Nov | `43dce59` | Empty skeleton |
| 1 Dec | `a5ac6cd` | First `LLMClient` + `config.py` (+ accidentally committed `__pycache__`) |
| 4 Dec | `d90c897` | **Async streaming** works; `response.py` types created |
| 4 Dec | `87ef1fe` | **SSE delta streaming** + usage parsing; first unit test |
| 4 Dec | `f53a223` / `0ea3406` | `Agent` + `AgentEvent` layer introduced; CLI consumes events |
| 5 Dec | `ea72355` / `38a9cd1` | Rich `TUI` added, then trimmed to a "compatible version" |
| 5 Dec | `7a0f4d0` | Commit titled "first working a.i message", end to end |
| 6 Dec | `43a7815` | `ContextManager`, the big `prompts/system.py`, `count_tokens` |
| 8 Dec | `343705d` | Agent uses `ContextManager`, so history is now part of the request |
| 8 Dec | `b27db2b` | `tools/base.py`: tool abstraction + OpenAI schema conversion |
| 8 Dec | `da09e02` | `read_file` tool, `utils/paths.py`, `truncate_text` |
