# 02 · File-by-file map

Use this file to build the mental picture of *where things are*. Depth on each topic is in its own
course. For every file: what it is for, its important symbols, who uses it, and what happens if you
change it.

**A trick for memorising it:** learn the folders as a sentence. *The **agent** talks to the model
through the **client**, decides what it sees with the **context** and **prompts**, acts with
**tools**, is kept in check by **safety**, announces itself to **hooks**, is set up by **config**
and shown by **ui**.*

---

## Entry point

### `main.py` (377 lines)
**Job:** the command line. Reads input, runs `/commands`, and turns agent events into screen output.

| Where | Symbol | Notes |
|---|---|---|
| [`main.py:29`](../main.py#L29) | `run_single` | One prompt, then exit. Can ask for approval only in a real terminal, not in a script. |
| [`main.py:40`](../main.py#L40) | `run_interactive` | The chat loop. |
| [`main.py:84`](../main.py#L84) | `_handle_ctrl_c` | Makes Ctrl+C stop the request and not the program. |
| [`main.py:108`](../main.py#L108) | `_ask_for_approval` | The callback that the safety layer uses to ask you. `_ask_question` is the same for the `ask_user` tool. |
| [`main.py:118`](../main.py#L118) | `_get_tool_kind` | Looks up a tool's kind so the panel gets the right colour. Returns `None` for an unknown tool. |
| [`main.py:123`](../main.py#L123) | `_create_snapshot` | Conversation to saved data. Used by `/save` and `/checkpoint`. |
| [`main.py:134`](../main.py#L134) | `_load_snapshot` | Saved data to a running session. Used by `/resume` and `/restore`. |
| [`main.py:164`](../main.py#L164) | `_process_message` | **The event router.** One `elif` per event type. |
| [`main.py:216`](../main.py#L216) | `_handle_command` | Every slash command. Returns `False` only to quit. |
| [`main.py:292`](../main.py#L292) | `/resume` | Loads a snapshot by session id. |
| [`main.py:342`](../main.py#L342) | `main` | Click command: optional `prompt`, and `--cwd`. |

**Change it when:** adding a slash command or showing a new event.
**If you…** delete the `TEXT_COMPLETE` branch, one-shot mode returns `None` and exits with code 1,
because `final_response` is set there.

---

## `agent/`: behaviour and lifetime

### `agent/run.py`
**Job:** works on one message until there is an outcome. The most important file in the repo. Course: [05](05-agent-and-react-loop.md).

| Symbol | Notes |
|---|---|
| `next_step` | What happens after a reply. The only place that decides it. |
| `Limits` | How often a problem may happen before the run ends. |
| `Run.go` | Start, hooks, the one exit with the outcome. |
| `Run._work` | Ask, remember, decide, up to `max_turns` times. |
| `Run._ask`, `_run_tools` | One request, and the tools it asked for. |

### `agent/check.py`
**Job:** `FinalCheck`: a second agent tries the work, its commands run again after each fix. The tools for it are in
`tools/check_case.py`. See [05](05-agent-and-react-loop.md), Part 4c.

### `agent/plan.py`
**Job:** `Plan` is what a plan must contain. `find_problems` checks it against the project, `PlannedWork.compare` checks the work
against it. No model is asked. See [13](13-safety-and-approval.md), Part 2b.

### `agent/outcome.py`, `agent/evidence.py`, `agent/progress.py`, `agent/trace.py`
How a run ended. Which checks ran. Whether it goes in circles. What happened, written to `data_dir/traces`.

### `agent/agent.py`
**Job:** the door for callers: `run`, and `__aenter__` and `__aexit__`, which connect and close things.

### `agent/session.py` (82 lines)
**Job:** builds and holds all the services of one conversation.

| Where | Symbol | Notes |
|---|---|---|
| [`agent/session.py:18`](../agent/session.py#L18) | `__init__` | Creates the services. No I/O to the network. |
| [`agent/session.py:41`](../agent/session.py#L41) | `initialize` | MCP, then discovery, then the context manager. Order matters. |
| [`agent/session.py:52`](../agent/session.py#L52) | `_load_memory` | Formats the saved memory for the prompt. |
| [`agent/session.py:73`](../agent/session.py#L73) | `get_stats` | Data for `/stats`. |

### `agent/events.py` (107 lines)
**Job:** the vocabulary between agent and UI. Seven event types, and one factory method for each.
`tool_call_complete` ([`agent/events.py:88`](../agent/events.py#L88)) flattens a `ToolResult` into plain values so the UI does
not need to know that class.

### `agent/persistence.py` (127 lines)
**Job:** saves and loads conversations as JSON. `SessionSnapshot` ([`agent/persistence.py:18`](../agent/persistence.py#L18)) is the
data; `PersistenceManager` ([`agent/persistence.py:48`](../agent/persistence.py#L48)) is the file handling. Course: [08](08-memory.md).

---

## `client/`: talking to the model

### `client/llm_client.py` (292 lines)
**Job:** the only file that uses the `openai` library. Course: [04](04-llm-client-and-streaming.md).

| Where | Symbol | Notes |
|---|---|---|
| [`client/llm_client.py:73`](../client/llm_client.py#L73) | `get_client` | Creates `AsyncOpenAI` on first use, then reuses it. |
| [`client/llm_client.py:86`](../client/llm_client.py#L86) | `_build_tools` | Wraps each schema as `{"type": "function", "function": …}`. |
| [`client/llm_client.py:105`](../client/llm_client.py#L105) | `chat_completion` | Public method. One request. Failures become `ERROR` events. |
| [`client/llm_client.py:195`](../client/llm_client.py#L195) | `_stream_response` | Parses chunks and joins tool arguments that arrive in fragments. |
| [`client/llm_client.py:291`](../client/llm_client.py#L291) | `_non_stream_response` | Used only for summaries. |

### `client/stop.py`
**Job:** names why the model stopped, for every finish reason and every error.

### `client/response.py` (97 lines)
**Job:** the data types for model output: `TextDelta`, `TokenUsage`, `ToolCall`, `ToolCallDelta`,
`StreamEvent`, `ToolResultMessage`, plus `parse_tool_call_arguments` ([`client/response.py:85`](../client/response.py#L85)), which
turns the model's JSON string into a dictionary.

---

## `context/` and `prompts/`: what the model sees

### `context/conversation.py`
**Job:** owns the log of the conversation and decides what the model sees. Course: [07](07-context-engineering.md).

| Symbol | Notes |
|---|---|
| `Entry`, `Kind` | One thing that happened, or one decision about what to show. Never changed. |
| `messages` | **The final word on what the model knows.** Changes nothing. |
| `limit`, `fits` | How large a request may be. |
| `clear_old_results`, `find_cut`, `shorten_results` | Ways to make room. |
| `find_broken_rules` | What must hold for every request. |

### `context/summary.py`, `context/results.py`
The text that stands for the start of a long conversation. Files with the full text of long results.

### `prompts/system.py` (344 lines)
**Job:** every word of instruction. `get_system_prompt` ([`prompts/system.py:7`](../prompts/system.py#L7)) joins up to nine
sections. Also holds the compaction prompt ([`prompts/system.py:301`](../prompts/system.py#L301)).
**Change it when:** you want different behaviour. No other file gives so much effect per character.

---

## `tools/`: what the agent can do

### `tools/base.py` (210 lines)
**Job:** the contract. `Tool` is the parent of every tool, and `ToolInvocation`, `ToolResult`,
`ToolConfirmation` and `FileDiff` are what goes in and comes out. Course: [06](06-tools.md).

### `tools/registry.py` (170 lines)
**Job:** the phone book and the gatekeeper. It maps names to tools, and `invoke`
([`tools/registry.py:64`](../tools/registry.py#L64)) is the only door to running one.

### `tools/discovery.py` (74 lines)
**Job:** loads Python files from `.ai-agent/tools/` and registers any `Tool` classes inside.

### `tools/subagents.py` (191 lines)
**Job:** a tool whose `execute` runs a whole new `Agent`. Course: [09](09-subagents.md).

### `tools/mcp/` (three files)
**Job:** `client.py` holds one connection, `mcp_manager.py` holds all of them, `mcp_tool.py` makes a
remote tool look like a local one. Course: [10](10-mcp.md).

### `tools/search/` (five files)
**Job:** what `grep`, `read_file` and `edit` share: ranking files, writing results, outlines, and who uses a function. Course:
[18](18-code-search.md).

### `codeindex/` (four files)
**Job:** turns source files into symbols and keeps them in an SQLite file. Used by `code_outline`, and its parser also by
`tools/search/`. Nothing else depends on it: without its packages, the agent still works. Course: [18](18-code-search.md).

### `tools/builtin/` (12 tools)

| File | Tool name | Kind | One line |
|---|---|---|---|
| `read_file.py` | `read_file` | read | Numbered lines, one function, or the outline of a large file |
| `write_file.py` | `write_file` | write | Create or overwrite a whole file |
| `edit_file.py` | `edit` | write | Replace a unique piece of text, and name who uses what changed |
| `shell.py` | `shell` | shell | Run a command with a timeout and a cleaned environment |
| `list_dir.py` | `list_dir` | read | Folders first, then files |
| `grep.py` | `grep` | read | Regex search in file contents, best files first |
| `glob.py` | `glob` | read | Find files by name pattern |
| `code_outline.py` | `code_outline` | read | Show the structure of a file or folder |
| `web_search.py` | `web_search` | network | DuckDuckGo search |
| `web_fetch.py` | `web_fetch` | network | Download a page as text |
| `todo.py` | `todos` | memory | Task list, for this session only |
| `memory.py` | `memory` | memory | Key and value notes, kept on disk |
| `background.py` | `background` | shell | Reads or stops what `shell` started with `background` |
| `present_plan.py` | `present_plan` | other | Only in plan mode: checks the plan, saves it, and asks you to start it |
| `ask_user.py` | `ask_user` | other | One question to the user, with up to four answers to pick from |

[`tools/builtin/__init__.py:30`](../tools/builtin/__init__.py#L30) returns this list. **A tool that is not in that list does not exist**
as far as the agent is concerned.

---

## `safety/`, `hooks/`, `config/`

| File | Job | Course |
|---|---|---|
| `safety/approval.py` | `ApprovalManager.authorize`: allow, ask or deny, with the reason. The only place that decides. Course: [13](13-safety-and-approval.md) |
| `safety/effects.py` | `Effects`: what a tool call will do. |
| `safety/commands.py` | What can be said about a command from its text. |
| `safety/trust.py` | Which project folders may bring tools, hooks and settings. |
| `hooks/hook_system.py` | Runs your shell commands on five events, passing details as environment variables. | [11](11-hooks.md) |
| `config/config.py` | The shape of every setting, as Pydantic models. Also loads `.env`. | [12](12-config.md) |
| `config/loader.py` | Finds, reads and merges the TOML files and `AGENT.MD`. Decides the data folder. | [12](12-config.md) |

---

## `ui/` and `utils/`

### `ui/tui.py` (622 lines)
**Job:** everything drawn on screen, using Rich.

| Where | Symbol | Notes |
|---|---|---|
| [`ui/tui.py:21`](../ui/tui.py#L21) | `AGENT_THEME` | Names such as `tool.write` mapped to colours. |
| [`ui/tui.py:51`](../ui/tui.py#L51) | `get_console` | One shared console for the whole program. |
| [`ui/tui.py:82`](../ui/tui.py#L82) | `stream_assistant_delta` | Prints text as it arrives. `markup=False` stops model text being read as styling. |
| [`ui/tui.py:129`](../ui/tui.py#L129) | `tool_call_start` | The "running" panel. |
| [`ui/tui.py:172`](../ui/tui.py#L172) | `_extract_read_file_code` | Reads `read_file`'s numbered lines back with a regex. |
| [`ui/tui.py:244`](../ui/tui.py#L244) | `tool_call_complete` | One branch per tool name. New tools use the final `else`, so they work without changes here. |
| [`ui/tui.py:557`](../ui/tui.py#L557) | `handle_confirmation` | The approval question. Default answer: no. |

**Hidden contract:** `read_file` writes lines as `f"{i:6}|{line}"` ([`tools/builtin/read_file.py:135`](../tools/builtin/read_file.py#L135))
and the UI parses exactly that at [`ui/tui.py:185`](../ui/tui.py#L185). Change one and you must change the other.

### `workspace/`

| File | What is in it |
|---|---|
| `workspace/workspace.py` | `Workspace`: reads and writes the files of the project, knows what the model has seen and what commands changed. |
| `workspace/windows_job.py` | `Job`: all processes of a command, so that they end together. |
| `workspace/background.py` | `BackgroundCommands`: what runs while the agent works, what is new, and what ended. |
| `workspace/history.py` | `FileHistory`: copies of files from before each request, for `/undo` and `/restore`. |
| `workspace/command.py` | `run_command`, `get_shell`, `kill_process_tree`. The only place that starts commands. |
| `workspace/match.py` | `find_matches`: which text an edit means. `show_nearest` if there is none. |
| `workspace/checks.py` | Which commands prove something, and which ones a project has for that. |
| `workspace/syntax.py` | `find_new_error`: does the file still parse? |

### `utils/`

| File | What is in it |
|---|---|
| `utils/files.py` | `list_files`, `classify`, `glob_to_regex`: which files belong to a project, and what they are. |
| `utils/text.py` | `count_tokens`, `truncate_text`, `truncate_middle`. Used by context, tools and UI. |
| `utils/paths.py` | `resolve_path`, `is_binary_file`, `display_path_rel_to_cwd`. |
| `utils/errors.py` | `AgentError` and `ConfigError`, which carry extra details with the message. |

---

## Everything else

| Path | What it is |
|---|---|
| `.env` | Optional: project name and objective. Ignored by git. `.env.example` is the template. |
| `.ai-agent/config.toml` | Your local settings, including the model, base URL and **API key**. Ignored by git. **Yours still points MCP at `/Users/rivaanranawat/…`**, so those two servers cannot start on this PC. The app says so and continues, but waiting for them costs about 10 seconds. Delete or correct those sections. |
| `.ai-agent/config.example.toml` | The committed template. |
| `.ai-agent/tools/test_tool.py` | The sample custom tool. Discovered automatically in this repo. |
| `scripts/test_tool.py` | The sample **hook** script. Despite its name it is not a tool: it writes one log line. |
| `evals/` | Scores for code search. See [18](18-code-search.md), Part 8. |
| `tests/` | Tests that use a scripted model. Run `python -m unittest`. No network needed. |
| `README.md` | The public description. |

## Recall check
Cover the right side and name the file:

| Question | File |
|---|---|
| Where is the list of built-in tools? | `tools/builtin/__init__.py` |
| Where is the limit of a request? | [`context/conversation.py`](../context/conversation.py) |
| Where does the loop stop? | [`agent/agent.py:117`](../agent/agent.py#L117) |
| Where are tool schemas built? | [`tools/base.py:176`](../tools/base.py#L176) |
| Where are secrets removed from the shell's environment? | [`tools/builtin/shell.py:165`](../tools/builtin/shell.py#L165) |
| Where is `AGENT.MD` read? | [`config/loader.py:64`](../config/loader.py#L64) |
| Where is the memory file name set? | `tools/builtin/memory.py`, `MEMORY_FILE_NAME` |
