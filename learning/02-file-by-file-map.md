# 02 · File-by-file map

Use this file to build the mental picture of *where things are*. Depth on each topic is in its own
course. For every file: what it is for, its important symbols, who uses it, and what happens if you
change it. `B7` style labels point to [15-bugs-and-gaps.md](15-bugs-and-gaps.md).

**A trick for memorising it:** learn the folders as a sentence. *The **agent** talks to the model
through the **client**, decides what it sees with the **context** and **prompts**, acts with
**tools**, is kept in check by **safety**, announces itself to **hooks**, is set up by **config**
and shown by **ui**.*

---

## Entry point

### `main.py` (348 lines)
**Job:** the command line. Reads input, runs `/commands`, and turns agent events into screen output.

| Where | Symbol | Notes |
|---|---|---|
| [`main.py:23`](../main.py#L23) | `run_single` | One prompt, then exit. Passes **no** approval callback (B6). |
| [`main.py:28`](../main.py#L28) | `run_interactive` | The chat loop. Passes `tui.handle_confirmation` as the callback. |
| [`main.py:66`](../main.py#L66) | `_get_tool_kind` | Looks up a tool's kind so the panel gets the right colour. Crashes on an unknown tool (B8). |
| [`main.py:76`](../main.py#L76) | `_process_message` | **The event router.** One `elif` per event type. |
| [`main.py:125`](../main.py#L125) | `_handle_command` | Every slash command. Returns `False` only to quit. |
| [`main.py:210`](../main.py#L210) | `/resume` | Builds a fresh `Session` and replays saved messages into it. |
| [`main.py:320`](../main.py#L320) | `main` | Click command: optional `prompt`, and `--cwd`. |

**Change it when:** adding a slash command or showing a new event.
**If you…** delete the `TEXT_COMPLETE` branch, one-shot mode returns `None` and exits with code 1,
because `final_response` is set there.

---

## `agent/`: behaviour and lifetime

### `agent/agent.py` (180 lines)
**Job:** the loop. The most important file in the repo. Course: [05](05-agent-and-react-loop.md).

| Where | Symbol | Notes |
|---|---|---|
| [`agent/agent.py:21`](../agent/agent.py#L21) | `run` | Adds the user message, wraps the loop with start, end and hooks. |
| [`agent/agent.py:37`](../agent/agent.py#L37) | `_agentic_loop` | Think, act, observe, up to `max_turns` times. |
| [`agent/agent.py:167-180`](../agent/agent.py#L167-L180) | `__aenter__`, `__aexit__` | Connects things on entry, closes the HTTP client and MCP servers on exit. |

### `agent/session.py` (91 lines)
**Job:** builds and holds all the services of one conversation.

| Where | Symbol | Notes |
|---|---|---|
| [`agent/session.py:19`](../agent/session.py#L19) | `__init__` | Creates the services. No I/O to the network. |
| [`agent/session.py:42`](../agent/session.py#L42) | `initialize` | MCP, then discovery, then the context manager. Order matters. |
| [`agent/session.py:53`](../agent/session.py#L53) | `_load_memory` | Reads `user_memory.json` and formats it for the prompt. |
| [`agent/session.py:82`](../agent/session.py#L82) | `get_stats` | Data for `/stats`. |

### `agent/events.py` (107 lines)
**Job:** the vocabulary between agent and UI. Seven event types, and one factory method for each.
`tool_call_complete` ([`agent/events.py:88`](../agent/events.py#L88)) flattens a `ToolResult` into plain values so the UI does
not need to know that class.

### `agent/persistence.py` (108 lines)
**Job:** saves and loads conversations as JSON. `SessionSnapshot` ([`agent/persistence.py:13`](../agent/persistence.py#L13)) is the
data; `PersistenceManager` ([`agent/persistence.py:43`](../agent/persistence.py#L43)) is the file handling. Course: [08](08-memory.md).

---

## `client/`: talking to the model

### `client/llm_client.py` (234 lines)
**Job:** the only file that uses the `openai` library. Course: [04](04-llm-client-and-streaming.md).

| Where | Symbol | Notes |
|---|---|---|
| [`client/llm_client.py:23`](../client/llm_client.py#L23) | `get_client` | Creates `AsyncOpenAI` on first use, then reuses it. |
| [`client/llm_client.py:36`](../client/llm_client.py#L36) | `_build_tools` | Wraps each schema as `{"type": "function", "function": …}`. |
| [`client/llm_client.py:55`](../client/llm_client.py#L55) | `chat_completion` | Public method. Retries, and turns failures into `ERROR` events. |
| [`client/llm_client.py:109`](../client/llm_client.py#L109) | `_stream_response` | Parses chunks. Loses fragmented tool arguments (B2). |
| [`client/llm_client.py:196`](../client/llm_client.py#L196) | `_non_stream_response` | Used only for compaction. |

### `client/response.py` (88 lines)
**Job:** the data types for model output: `TextDelta`, `TokenUsage`, `ToolCall`, `ToolCallDelta`,
`StreamEvent`, `ToolResultMessage`, plus `parse_tool_call_arguments` ([`client/response.py:81`](../client/response.py#L81)), which
turns the model's JSON string into a dictionary.

---

## `context/` and `prompts/`: what the model sees

### `context/manager.py` (210 lines)
**Job:** owns the message list. Course: [07](07-context-engineering.md).

| Where | Symbol | Notes |
|---|---|---|
| [`context/manager.py:13`](../context/manager.py#L13) | `MessageItem` | One message, plus bookkeeping the model never sees. |
| [`context/manager.py:96`](../context/manager.py#L96) | `get_messages` | **The final word on what the model knows.** |
| [`context/manager.py:112`](../context/manager.py#L112) | `needs_compression` | Over 80% of the window? |
| [`context/manager.py:124`](../context/manager.py#L124) | `replace_with_summary` | Swaps the history for three messages. |
| [`context/manager.py:174`](../context/manager.py#L174) | `prune_tool_outputs` | Blanks old tool results. |

### `context/compaction.py` (92 lines)
**Job:** asks the model to summarise the conversation. `compress` returns `(summary, usage)`, or
`(None, None)` if anything goes wrong, so a failed summary never breaks the agent.

### `context/loop_detector.py` (49 lines)
**Job:** remembers the last 20 actions and reports three identical ones, or a repeating cycle.

### `prompts/system.py` (333 lines)
**Job:** every word of instruction. `get_system_prompt` ([`prompts/system.py:7`](../prompts/system.py#L7)) joins up to nine
sections. Also holds the compaction prompt ([`prompts/system.py:290`](../prompts/system.py#L290)) and the loop-breaker prompt
([`prompts/system.py:319`](../prompts/system.py#L319)).
**Change it when:** you want different behaviour. No other file gives so much effect per character.

---

## `tools/`: what the agent can do

### `tools/base.py` (193 lines)
**Job:** the contract. `Tool` is the parent of every tool, and `ToolInvocation`, `ToolResult`,
`ToolConfirmation` and `FileDiff` are what goes in and comes out. Course: [06](06-tools.md).

### `tools/registry.py` (156 lines)
**Job:** the phone book and the gatekeeper. It maps names to tools, and `invoke`
([`tools/registry.py:68`](../tools/registry.py#L68)) is the only door to running one.

### `tools/discovery.py` (70 lines)
**Job:** loads Python files from `.ai-agent/tools/` and registers any `Tool` classes inside.

### `tools/subagents.py` (148 lines)
**Job:** a tool whose `execute` runs a whole new `Agent`. Course: [09](09-subagents.md).

### `tools/mcp/` (three files)
**Job:** `client.py` holds one connection, `mcp_manager.py` holds all of them, `mcp_tool.py` makes a
remote tool look like a local one. Course: [10](10-mcp.md).

### `tools/builtin/` (11 tools)

| File | Tool name | Kind | One line |
|---|---|---|---|
| `read_file.py` | `read_file` | read | Numbered lines, with paging and a token cap |
| `write_file.py` | `write_file` | write | Create or overwrite a whole file |
| `edit_file.py` | `edit` | write | Replace an exact, unique piece of text |
| `shell.py` | `shell` | shell | Run a command with a timeout and a cleaned environment |
| `list_dir.py` | `list_dir` | read | Folders first, then files |
| `grep.py` | `grep` | read | Regex search in file contents |
| `glob.py` | `glob` | read | Find files by name pattern |
| `web_search.py` | `web_search` | network | DuckDuckGo search |
| `web_fetch.py` | `web_fetch` | network | Download a page as text |
| `todo.py` | `todos` | memory | Task list, for this session only |
| `memory.py` | `memory` | memory | Key and value notes, kept on disk |

[`tools/builtin/__init__.py:28`](../tools/builtin/__init__.py#L28) returns this list. **A tool that is not in that list does not exist**
as far as the agent is concerned.

---

## `safety/`, `hooks/`, `config/`

| File | Job | Course |
|---|---|---|
| `safety/approval.py` | `ApprovalManager.check_approval` answers approved, rejected or needs confirmation. Two lists of regex patterns classify shell commands. | [13](13-safety-and-approval.md) |
| `hooks/hook_system.py` | Runs your shell commands on five events, passing details as environment variables. | [11](11-hooks.md) |
| `config/config.py` | The shape of every setting, as Pydantic models. Reads secrets from the environment. | [12](12-config.md) |
| `config/loader.py` | Finds, reads and merges the TOML files and `AGENT.MD`. Decides the data folder. | [12](12-config.md) |

---

## `ui/` and `utils/`

### `ui/tui.py` (620 lines)
**Job:** everything drawn on screen, using Rich.

| Where | Symbol | Notes |
|---|---|---|
| [`ui/tui.py:21`](../ui/tui.py#L21) | `AGENT_THEME` | Names such as `tool.write` mapped to colours. |
| [`ui/tui.py:51`](../ui/tui.py#L51) | `get_console` | One shared console for the whole program. |
| [`ui/tui.py:82`](../ui/tui.py#L82) | `stream_assistant_delta` | Prints text as it arrives. `markup=False` stops model text being read as styling. |
| [`ui/tui.py:131`](../ui/tui.py#L131) | `tool_call_start` | The "running" panel. |
| [`ui/tui.py:174`](../ui/tui.py#L174) | `_extract_read_file_code` | Reads `read_file`'s numbered lines back with a regex. |
| [`ui/tui.py:246`](../ui/tui.py#L246) | `tool_call_complete` | One branch per tool name. New tools use the final `else`, so they work without changes here. |
| [`ui/tui.py:556`](../ui/tui.py#L556) | `handle_confirmation` | The approval question. Default answer: no. |

**Hidden contract:** `read_file` writes lines as `f"{i:6}|{line}"` ([`tools/builtin/read_file.py:98`](../tools/builtin/read_file.py#L98))
and the UI parses exactly that at [`ui/tui.py:187`](../ui/tui.py#L187). Change one and you must change the other.

### `utils/`

| File | What is in it |
|---|---|
| `utils/text.py` | `count_tokens`, `truncate_text`. Used by context, tools and UI. |
| `utils/paths.py` | `resolve_path`, `is_binary_file`, `ensure_parent_directory`, `display_path_rel_to_cwd`. |
| `utils/errors.py` | `AgentError` and `ConfigError`, which carry extra details with the message. |

---

## Everything else

| Path | What it is |
|---|---|
| `.env` | Your secrets. Ignored by git. `.env.example` is the template. |
| `.ai-agent/config.toml` | Your local settings. Ignored by git. **Yours still points MCP at `/Users/rivaanranawat/…` and calls `python3`**, so those servers cannot connect on this PC. |
| `.ai-agent/config.example.toml` | The committed template. |
| `.ai-agent/tools/test_tool.py` | The sample custom tool. Discovered automatically in this repo. |
| `scripts/test_tool.py` | The sample **hook** script. Despite its name it is not a tool: it writes one log line. |
| `apply_patch.py` | Dead code. It imports from `unified_agent`, a package that does not exist here, and nothing imports it (B36). |
| `README.md` | The public description. Some claims run ahead of the code: see [15](15-bugs-and-gaps.md). |

## Recall check
Cover the right side and name the file:

| Question | File |
|---|---|
| Where is the list of built-in tools? | `tools/builtin/__init__.py` |
| Where is the 80% rule? | [`context/manager.py:116`](../context/manager.py#L116) |
| Where does the loop stop? | [`agent/agent.py:104`](../agent/agent.py#L104) |
| Where are tool schemas built? | [`tools/base.py:163`](../tools/base.py#L163) |
| Where are secrets removed from the shell's environment? | [`tools/builtin/shell.py:143`](../tools/builtin/shell.py#L143) |
| Where is `AGENT.MD` read? | [`config/loader.py:63`](../config/loader.py#L63) |
| Where is the memory file name set? | [`tools/builtin/memory.py:28`](../tools/builtin/memory.py#L28) and [`agent/session.py:56`](../agent/session.py#L56) |
