# 01 · Architecture and flow

## 1. What a coding agent is

A language model can only produce text. It cannot open a file or run a test. A **coding agent** is
the program around the model that fixes this. People call that program the **harness**. It does
five jobs:

1. Shows the model the right information (context).
2. Offers it actions it may request (tools).
3. Runs those actions safely (registry and approval).
4. Feeds the results back (the loop).
5. Shows a human what is going on (events and UI).

This repo is a harness. The model is rented from an API and can be swapped in `config.toml`, under `[model]`.

## 2. The parts

```
 YOU
  │  text                                              ▲ panels, streamed text
  ▼                                                    │
┌───────────────────────── main.py (CLI) ── ui/tui.py ─┴──────────┐
│ reads input, handles /commands, turns AgentEvents into screen   │
└───────────────┬─────────────────────────────────▲───────────────┘
                │ agent.run(message)              │ yields AgentEvent
┌───────────────▼─────────────── agent/agent.py ──┴───────────────┐
│ THE LOOP: build context → call model → run tools → repeat       │
└───────────────┬─────────────────────────────────────────────────┘
                │ everything the loop needs hangs off one object
┌───────────────▼──────────── agent/session.py (Session) ─────────┐
│  client            talks to the model         client/           │
│  context_manager   what the model sees        context/, prompts/│
│  chat_compactor    summarises history         context/          │
│  loop_detector     spots repetition           context/          │
│  tool_registry     finds and runs tools       tools/            │
│  discovery_manager loads custom tools         tools/discovery.py│
│  mcp_manager       external tool servers      tools/mcp/        │
│  approval_manager  may this run?              safety/           │
│  hook_system       runs your scripts          hooks/            │
└─────────────────────────────────────────────────────────────────┘
  config/ is passed to almost everyone.   utils/ is used by everyone.
```

**The one sentence to remember:** `Agent` is the behaviour, `Session` is the toolbox. `Agent` has
one method that matters, the loop. `Session` builds and holds the nine services the loop uses.

Why split them? `/resume` needs to swap the whole state of a conversation while the agent keeps
running. It does that with one line: `self.agent.session = session` at [`main.py:158`](../main.py#L158). If the state
lived inside `Agent`, that would mean rebuilding the agent.

## 3. Start-up, in order

Order matters here, and "why this order?" is a common follow-up question.

| # | Where | What happens |
|---|---|---|
| 1 | [`main.py:377`](../main.py#L377) | The last line calls `main()`. Click parses `prompt` and `--cwd`. |
| 2 | [`config/config.py:17`](../config/config.py#L17) | Already done by the import: `.env` is loaded, for the project name and objective. |
| 3 | [`main.py:352`](../main.py#L352) | `load_config` merges the TOML files and builds one `Config`. |
| 4 | [`main.py:357`](../main.py#L357) | `config.validate()` checks for an API key and a real folder. |
| 5 | [`main.py:368-373`](../main.py#L368-L373) | With a prompt: `run_single`. Without: `run_interactive`. `asyncio.run` starts the event loop. |
| 6 | [`agent/agent.py:19`](../agent/agent.py#L19) | `Agent.__init__` creates a `Session`. |
| 7 | [`agent/session.py:20-34`](../agent/session.py#L20-L34) | The session builds its services. The registry already contains the 13 built-in tools and 2 subagents. **No network yet.** |
| 8 | [`agent/agent.py:181`](../agent/agent.py#L181) | Entering `async with Agent(...)` calls `session.initialize()`. |
| 9 | [`agent/session.py:42-43`](../agent/session.py#L42-L43) | MCP servers connect, and their tools join the registry. |
| 10 | [`agent/session.py:45`](../agent/session.py#L45) | Custom tools are discovered and join the registry. |
| 11 | [`agent/session.py:46-50`](../agent/session.py#L46-L50) | Only now is the `ContextManager` built, because the system prompt **lists the tools** and includes saved memory. |

Step 11 must be last. If the context were built in `__init__`, the prompt would not mention MCP or
custom tools. That is also why `context_manager` starts as `None` at [`agent/session.py:22`](../agent/session.py#L22), and why
`initialize` is separate from `__init__`: a constructor cannot `await`.

## 4. One request, start to finish

You type: *"what does config.py do?"*

| Step | Where | What happens |
|---|---|---|
| 1 | [`main.py:62`](../main.py#L62) | The line is read. It does not start with `/`, so it goes to `_process_message`. |
| 2 | [`main.py:171`](../main.py#L171) | `async for event in self.agent.run(message)` starts pulling events. |
| 3 | [`agent/agent.py:23`](../agent/agent.py#L23) | `before_agent` hooks run. |
| 4 | [`agent/agent.py:26`](../agent/agent.py#L26) | Your message joins the history. |
| 5 | [`agent/agent.py:42`](../agent/agent.py#L42) | Turn 1 starts. |
| 6 | [`agent/agent.py:47`](../agent/agent.py#L47) | Is the context over 80% full? No. |
| 7 | [`agent/agent.py:56`](../agent/agent.py#L56) | All tool schemas are collected. |
| 8 | [`agent/agent.py:61-64`](../agent/agent.py#L61-L64) | The messages and schemas are sent to the model. |
| 9 | [`client/llm_client.py:178`](../client/llm_client.py#L178) | Chunks stream in. The model asks for `read_file`. |
| 10 | [`agent/agent.py:70-72`](../agent/agent.py#L70-L72) | The finished `ToolCall` is collected. |
| 11 | [`agent/agent.py:91`](../agent/agent.py#L91) | The assistant's message, with its tool request, joins the history. |
| 12 | [`agent/agent.py:128`](../agent/agent.py#L128) | `TOOL_CALL_START` is yielded, and the TUI draws a "running" panel. |
| 13 | [`agent/agent.py:140`](../agent/agent.py#L140) | `tool_registry.invoke(...)`: look up, validate, hook, approve, execute, hook. |
| 14 | [`agent/agent.py:148`](../agent/agent.py#L148) | `TOOL_CALL_COMPLETE` is yielded, and the panel shows highlighted code. |
| 15 | [`agent/agent.py:162-166`](../agent/agent.py#L162-L166) | The result joins the history as a `tool` message. |
| 16 | [`agent/agent.py:168`](../agent/agent.py#L168) | Is the agent repeating itself? No. |
| 17 | [`agent/agent.py:42`](../agent/agent.py#L42) | Turn 2. The model now sees the file and streams an answer. |
| 18 | [`agent/agent.py:117-123`](../agent/agent.py#L117-L123) | No tool calls this time, so the loop returns. **This is how the agent decides it is done.** |
| 19 | [`agent/agent.py:36-37`](../agent/agent.py#L36-L37) | `after_agent` hooks run and `AGENT_END` is yielded. |

Verified event order for this exact shape of request:
`agent_start, tool_call_start, tool_call_complete, text_delta, text_complete, agent_end`.

## 5. The pattern that holds it together: a chain of async generators

```
LLMClient._stream_response   yields StreamEvent   raw chunks made tidy
   └▶ chat_completion        yields StreamEvent   adds retries, turns errors into events
        └▶ _agentic_loop     yields AgentEvent    adds tools, history, turns
             └▶ Agent.run    yields AgentEvent    adds start, end and hooks
                  └▶ CLI._process_message         draws
```

Each layer pulls from the one below, adds one responsibility, and passes results up. Three benefits:

- **Speed you can feel.** A word is on screen as soon as it arrives.
- **Separation.** `grep` for `print` in `agent/agent.py` and you will find none.
- **Reuse.** A subagent consumes the very same `agent.run()` stream, but collects the events
  instead of drawing them ([`tools/subagents.py:115`](../tools/subagents.py#L115)). One interface, two very different consumers.

## 6. Two event vocabularies

| | `StreamEvent` | `AgentEvent` |
|---|---|---|
| Defined in | [`client/response.py:61`](../client/response.py#L61) | [`agent/events.py:26`](../agent/events.py#L26) |
| Says | what the **API** sent | what the **agent** is doing |
| Types | text delta, tool call start / delta / complete, message complete, error | agent start / end / error, tool start / complete, text delta / complete |
| Shape | one class, typed optional fields | a type plus a `data` dictionary |
| Consumer | the agent loop | the CLI and subagents |

The agent translates the first into the second. That is why changing provider never touches the UI.

## 7. Where state lives, and how long it lasts

| State | Lives in | Dies when |
|---|---|---|
| Model, base URL, API key | `[model]` in `config.toml`, copied into `Config` | you edit the file |
| Settings | `Config` object | the process ends |
| Conversation | `ContextManager._messages` | the session ends, unless you `/save` |
| System prompt | `ContextManager._system_prompt` | fixed when the session starts |
| Todo list | `TodosTool._todos` | the session ends |
| Recent actions | `LoopDetector._history`, last 20 | the session ends |
| MCP connections | `MCPManager._clients` | the session ends |
| User memory | `user_memory.json` on disk | you delete it |
| Saved sessions, checkpoints | JSON on disk | you delete them |

## 8. Who imports whom

```
main ─▶ agent.agent ─▶ agent.session ─▶ client.llm_client ─▶ client.response
                                     ├▶ context.manager ─▶ prompts.system ─▶ tools.base
                                     ├▶ tools.registry ─▶ hooks, safety, tools.builtin, tools.subagents
                                     ├▶ tools.discovery, tools.mcp.*
                                     └▶ hooks.hook_system, safety.approval
tools.base ─▶ config.config            (the two files everyone depends on)
tools.subagents ─ ─ ─▶ agent.agent     (only INSIDE execute(), at run time)
```

That last dotted arrow is worth knowing. `agent.agent` needs the registry, the registry needs
subagents, and a subagent needs `Agent`. At the top of the file that would be a **circular import**
and Python would fail on start. Moving the import inside the function ([`tools/subagents.py:70-71`](../tools/subagents.py#L70-L71))
delays it until the first call, when every module has finished loading.

## 9. How the project grew

| Date | Step |
|---|---|
| 30 Nov to 4 Dec | Empty repo, then an async client, then SSE streaming |
| 4 to 5 Dec | The `Agent` class and its events, then the Rich UI, then the first real answer |
| 6 to 8 Dec | Context manager, system prompt, tool base class, `read_file`, registry |
| 10 Dec | TOML configuration |
| 11 to 12 Dec | Loop detector and compaction |
| 13 Dec | The full tool suite, MCP, subagents, hooks, safety, sessions and the README in one commit (`3b3ccba`) |
| 15 Dec | A bug-fixing round: about 50 fixes and a test suite of 85 tests. The story is in [15](15-bugs-and-gaps.md) |

## Recall check
1. Why does `Session` have `initialize()` as well as `__init__`?
2. Why must the `ContextManager` be created last?
3. What exactly tells the loop to stop?
4. Why is `Agent` imported inside a function in `tools/subagents.py`?
5. Which layer would you change to support a provider with a different API?

<details><summary>Answers</summary>

1. Connecting MCP servers needs `await`, and `__init__` cannot be async.
2. The system prompt lists every tool, so all tools must be registered first.
3. A model reply that contains no tool calls ([`agent/agent.py:117`](../agent/agent.py#L117)). Also an upper limit of `max_turns`.
4. To break a circular import.
5. Only `client/`. It must still yield the same `StreamEvent`s.
</details>
