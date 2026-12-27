# 17 · Revision sheet

Everything in one place, for the night before. If a line surprises you, go back to its course.

---

## 1. In one breath
*Click CLI → `Agent` → loop: context + schemas → model stream → tool calls? → registry (validate, hook,
approve, run, hook) → results to history → repeat. No tool call means done. Events go up to the UI.*

## 2. Numbers

| | |
|---|---|
| Built-in tools / subagents | 13 / 2 |
| `max_turns` | 100. Investigator 20, reviewer 10 |
| Subagent time limit | 600 s / 300 s |
| Context window default | 256,000 tokens |
| Summarise above | 240,000 of 256,000: room for the reply stays free |
| Prune: protect / minimum | 40,000 / 20,000 |
| Model attempts | 4, waiting 1, 2, 4 s |
| `read_file` limits | 10 MB, 25,000 tokens |
| `shell` limits | 120 s default, 600 s most, 30,000 characters (start and end kept) |
| `web_fetch` limit | 100 KB |
| `grep` / `glob` limits | about 1,500 tokens, best files first / 100 names |
| Repetition | same call and same result: warning at 3, stop at 5. 6 failed turns: stop |
| Tests | 230 |
| Hook / MCP start time limit | 30 s / 10 s |
| System prompt / tool schemas | about 3,200 / 2,400 tokens |

## 3. Files, one line each

| File | Remember it as |
|---|---|
| `main.py` | input, commands, event router |
| `agent/run.py` | **the loop** |
| `agent/session.py` | the toolbox |
| `agent/events.py` | what the agent announces |
| `agent/persistence.py` | save and load |
| `client/llm_client.py` | API, streaming, retries |
| `client/response.py` | shapes of model output |
| `context/conversation.py` | the message list, pruning |
| `context/summary.py` | summarising |
| `agent/progress.py` | repetition |
| `prompts/system.py` | all instructions |
| `tools/base.py` | what a tool is |
| `tools/registry.py` | find, check, run |
| `tools/discovery.py` | tools from outside |
| `tools/subagents.py` | an agent as a tool |
| `tools/search/*` | rank, report, outline, who uses this |
| `codeindex/*` | syntax trees and the SQLite index |
| `utils/files.py` | which files belong to a project |
| `tools/mcp/*` | connect, manage, adapt |
| `safety/approval.py` | may it run? |
| `hooks/hook_system.py` | your scripts on events |
| `config/config.py` / `loader.py` | what settings are / where they come from |
| `ui/tui.py` | drawing |

## 4. Every data model

### Pydantic: checks data from outside

| Model | File | Fields |
|---|---|---|
| `Config` | `config/config.py` | model, cwd, shell_environment, hooks_enabled, hooks, approval, max_turns, data_dir, mcp_servers, allowed_tools, developer_instructions, user_instructions, debug |
| `ModelConfig` | `config/config.py` | name, base_url, api_key, temperature, context_window |
| `ShellEnvironmentPolicy` | `config/config.py` | ignore_default_excludes, exclude_patterns, set_vars |
| `MCPServerConfig` | `config/config.py` | enabled, startup_timeout_sec, command, args, env, cwd, url, transport |
| `HookConfig` | `config/config.py` | name, trigger, command, script, timeout_sec, enabled |
| `ReadFileParams` | `tools/builtin/read_file.py` | path, offset, limit |
| `WriteFileParams` | `tools/builtin/write_file.py` | path, content, create_directories |
| `EditParams` | `tools/builtin/edit_file.py` | path, old_string, new_string, replace_all |
| `ShellParams` | `tools/builtin/shell.py` | command, timeout, cwd |
| `ListDirParams` | `tools/builtin/list_dir.py` | path, include_hidden |
| `GrepParams` | `tools/builtin/grep.py` | pattern, path, case_insensitive |
| `GlobParams` | `tools/builtin/glob.py` | pattern, path |
| `WebSearchParams` | `tools/builtin/web_search.py` | query, max_results |
| `WebFetchParams` | `tools/builtin/web_fetch.py` | url, timeout |
| `TodosParams` | `tools/builtin/todo.py` | action, id, content |
| `MemoryParams` | `tools/builtin/memory.py` | action, key, value |
| `SubagentParams` | `tools/subagents.py` | goal |

### Dataclasses: carry data inside

| Model | File | Fields |
|---|---|---|
| `TextDelta` | `client/response.py` | content |
| `TokenUsage` | `client/response.py` | prompt_tokens, completion_tokens, total_tokens, cached_tokens |
| `ToolCallDelta` | `client/response.py` | call_id, name, arguments_delta |
| `ToolCall` | `client/response.py` | call_id, name, arguments |
| `StreamEvent` | `client/response.py` | type, text_delta, error, finish_reason, tool_call_delta, tool_call, usage |
| `ToolResultMessage` | `client/response.py` | tool_call_id, content, is_error |
| `AgentEvent` | `agent/events.py` | type, data |
| `SessionSnapshot` | `agent/persistence.py` | session_id, created_at, updated_at, turn_count, messages, total_usage |
| `Entry` | `context/conversation.py` | kind, content, calls, finished, call_id, success, until, max_chars |
| `ToolInvocation` | `tools/base.py` | params, cwd, workspace, confirmation_callback, ask_user |
| `ToolResult` | `tools/base.py` | success, output, error, metadata, truncated, diff, exit_code |
| `ToolConfirmation` | `tools/base.py` | tool_name, params, description, diff, affected_paths, command, is_dangerous |
| `FileDiff` | `tools/base.py` | path, old_content, new_content, is_new_file, is_deletion |
| `ApprovalContext` | `safety/approval.py` | tool_name, params, is_mutating, affected_paths, command, is_dangerous |
| `SubagentDefinition` | `tools/subagents.py` | name, description, goal_prompt, allowed_tools, max_turns, timeout_seconds |
| `MCPToolInfo` | `tools/mcp/client.py` | name, description, input_schema, server_name |

### Enums

| Enum | Values |
|---|---|
| `StreamEventType` | text_delta, message_complete, error, tool_call_start, tool_call_delta, tool_call_complete |
| `AgentEventType` | agent_start, agent_end, agent_error, tool_call_start, tool_call_complete, text_delta, text_complete |
| `ToolKind` | read, write, shell, network, memory, mcp |
| `ApprovalPolicy` | on-request, on-failure, auto, auto-edit, never, yolo |
| `ApprovalDecision` | approved, rejected, needs_confirmation |
| `HookTrigger` | before_agent, after_agent, before_tool, after_tool, on_error |
| `MCPServerStatus` | disconnected, connecting, connected, error |

### The language model
Set by `name` under `[model]` in `config.toml`, next to `base_url` and `api_key`. The built-in default is `mistralai/devstral-2512:free`. Any OpenAI-compatible API works.

## 5. The classes that do the work

| Class | Key methods |
|---|---|
| `CLI` | `run_single`, `run_interactive`, `_process_message`, `_handle_command`, `_load_snapshot` |
| `Agent`, `Run` | `run`; `go`, `_work`, `_ask`, `_run_tools`; and `next_step` |
| `Session` | `initialize`, `_load_memory`, `get_stats` |
| `LLMClient` | `chat_completion`, `_stream_response`, `_non_stream_response` |
| `Conversation` | `messages`, `add_…`, `limit`, `fits`, `clear_old_results`, `find_cut`, `shorten_results`, `find_broken_rules` |
| `Run._make_room` | `compress` |
| `Progress` | `start_turn`, `record`, `end_turn` |
| `Tool` | `execute`, `validate_params`, `is_mutating`, `get_confirmation`, `to_openai_schema` |
| `ToolRegistry` | `register`, `get_schemas`, `invoke` |
| `ToolDiscoveryManager` | `discover_all` |
| `MCPManager` / `MCPClient` / `MCPTool` | `initialize`, `register_tools` / `connect`, `call_tool` / `execute` |
| `SubagentTool` | `execute` |
| `ApprovalManager` | `check_approval`, `request_confirmation` |
| `HookSystem` | `trigger_before_tool` and four more |
| `PersistenceManager` | `save_session`, `load_session`, `save_checkpoint`, `load_checkpoint`, `list_checkpoints` |
| `TUI` | `tool_call_start`, `tool_call_complete`, `handle_confirmation` |

## 6. Sequences to recite

**Start:** `.env` (name, objective) → TOML merge (model, URL, key, the rest) → `Config` → `Session` services → MCP connect → MCP tools → custom tools →
memory → system prompt.

**Turn:** make room → think → remember → finished? → act → observe → look after.

**`invoke`:** find → validate → before hook → confirmation → approval → execute → after hook.

**Schema:** `Params` class → `to_openai_schema` → `get_schemas` → `_build_tools` → API.

**Result:** `ToolResult` → `to_model_output` → `ToolResultMessage` → `add_tool_result` → `get_messages`.

**Memory:** tool writes JSON → next start `_load_memory` → system prompt.

## 7. Patterns and where

| Pattern | Where |
|---|---|
| Event-driven, generator pipeline | client → agent → CLI |
| Abstract base class, polymorphism | `Tool` and its families |
| Registry | `ToolRegistry` |
| Plugin loading | `discovery.py` |
| Adapter | `MCPTool` |
| Factory methods | `AgentEvent`, `ToolResult` |
| Dependency injection | `confirmation_callback`, `Config` |
| Singleton | `get_console` |
| Lazy creation | `get_client` |
| Async context manager | `Agent` |

## 8. Ideas in one line

| Term | Meaning |
|---|---|
| Agent | A model using tools in a loop, choosing its own next step |
| ReAct | Reason, act, observe, repeat |
| Harness | The program around the model |
| Context engineering | Choosing what the model sees now |
| Context rot | Quality drops as the window fills |
| Pruning / compaction | Empty old results / replace history with a summary |
| Prompt caching | An unchanged beginning is cheaper |
| Function calling | The model asks for a tool in JSON |
| MCP | A standard plug for tools in other programs |
| Subagent | A helper with its own context that returns a summary |
| Hook | Your command, run every time, with no model involved |
| Prompt injection | Instructions hidden in data |
| Excessive agency | More power than the job needs |
| Fail closed | When unsure, refuse |
| Atomic write | Write aside, then swap |
| LSTM | A neural network layer. **Not used here** |

## 9. Is it…?

| Question | Answer |
|---|---|
| A sliding window? | No. Pruning, then summarising |
| Cyclic or acyclic? | Cyclic loop, append-only history |
| Multi-threaded? | No. One thread, one event loop |
| Running tools in parallel? | No. One after another |
| Using a vector database? | No. Memory is a JSON file, code search is BM25. Vectors were tested and added too little |
| Using a framework? | No. `openai` for the API and `fastmcp` for MCP |
| Sandboxed? | No |
| Tested? | Yes, 220 tests with a scripted model. Search is scored on real commits. A real model has answered 11 prompts with the current `grep`: 10 right, one of them hedged, and 1 misleading |

## 10. Bugs worth telling

All fixed. The full stories are in [15](15-bugs-and-gaps.md).
1. **Fragments lost** ([`client/llm_client.py:249`](../client/llm_client.py#L249)): one wrong indent. It worked on some providers only.
2. **Approval fell through** ([`safety/approval.py:158`](../safety/approval.py#L158)): right decision, then forgotten.
3. **Python instead of JSON** ([`agent/agent.py:101`](../agent/agent.py#L101)): `str()` where `json.dumps()` belongs.
4. **Emoji erased memory** ([`tools/builtin/memory.py:56`](../tools/builtin/memory.py#L56)): no encoding, not atomic.
5. **Installed package hid a folder** (`config/`): namespace packages lose.

Each has a symptom, a cause, a proof, a fix and a test. That is a complete interview answer.

## 11. Where do I go to…

| | |
|---|---|
| add a tool | new file in `tools/builtin/` + `__init__.py` (import and list) |
| add a subagent | `tools/subagents.py` (definition and list) |
| change model, provider or key | `.ai-agent/config.toml`, `[model]` |
| add an MCP server or a hook | `.ai-agent/config.toml` |
| add a setting | `config/config.py` + the code that uses it |
| add a command | `main.py`, `_handle_command` + `show_help` |
| add an event | `agent/events.py` → `agent/agent.py` → `main.py` → `ui/tui.py` |
| change behaviour | `prompts/system.py` |
| change context rules | `context/conversation.py` |
| change search results | `tools/search/ranking.py`, then `evals/run_commits.py` |
| change permissions | `safety/approval.py` |
| change the loop | `agent/run.py` |
