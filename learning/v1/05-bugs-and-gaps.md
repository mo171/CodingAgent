# 05 · Verified Bugs, Gaps and Their Fixes

> **Status: Bugs 1–10 are FIXED (8 Dec 2026, not yet committed).** After the fix:
> `python main.py "Reply with exactly three words: hello from agent"` streamed `hello from agent`
> and exited with code 0; `python -m unittest tests.test_llm_client` passes. The write-ups stay
> below as the before/after story. Severity 3 and 4 items are **still open**.

Every bug below was **reproduced** by running the code in your `.venv` (Python 3.14.7) on
8 Dec 2026. The "Proof" lines are real output. Knowing these cold is interview gold: *"what would
you fix first?"* or *"I see a bug here, can you find it?"*

> **The fixes for Bugs 1–10 were first tested** on a throwaway copy of the repo, then applied. With all ten applied:
> the agent constructs, roles come out as `['system', 'user', 'assistant']`, `validate_params({})`
> returns `["Parameter 'path': Field required"]`, `read_file` returns
> `"Showing lines 2-4 of 20"` + numbered lines, a 20,000-line file is truncated with
> `"... [truncated 20000 total lines]"`, binary detection works, and
> `python -m unittest tests.test_llm_client` passes (`Ran 1 test … OK`).

---

## Severity 1: the app didn't run (all fixed)

### Bug 1: startup crash: `get_system_prompt()` needs `config` (✅ fixed 8 Dec 2026)
- **Where:** [context/manager.py:25](https://github.com/mo171/CodingAgent/blob/9190ba2/context/manager.py#L25) calls `get_system_prompt()`, but
  [prompts/system.py:6-10](https://github.com/mo171/CodingAgent/blob/9190ba2/prompts/system.py#L6-L10) requires `config` (it reads `config.cwd`,
  `config.developer_instructions`, `config.user_instructions`).
- **Proof:** `python main.py "hi"` →
  ```
  File "context\manager.py", line 25, in __init__
      self._system_prompt = get_system_prompt()
  TypeError: get_system_prompt() missing 1 required positional argument: 'config'
  ```
- **Why it happened:** `prompts/system.py` was adapted from a larger project that had a
  `config/config.py` with a `Config` class (see the commented import on line 3).
- **Fix (proper):** add a `Config` dataclass to `config.py`:
  ```python
  from dataclasses import dataclass, field
  from pathlib import Path

  @dataclass
  class Config:
      model_name: str | None = MODEL
      cwd: Path = field(default_factory=Path.cwd)
      developer_instructions: str | None = None
      user_instructions: str | None = None
  ```
  then in `context/manager.py`: `self._system_prompt = get_system_prompt(config.Config())`.
- **Lesson:** when you paste code from elsewhere, grep for every attribute it reads.

### Bug 2: assistant replies were stored as `"user"` (✅ fixed 8 Dec 2026)
- **Where:** [context/manager.py:43](https://github.com/mo171/CodingAgent/blob/9190ba2/context/manager.py#L43), `role="user"` inside `add_assistant_message`.
- **Effect:** on turn 2 the model sees two user messages in a row and thinks *you* wrote its last
  answer. It breaks multi-turn coherence and, later, tool calling (the assistant message carrying
  `tool_calls` *must* have role `assistant`).
- **Fix:** `role="assistant"`. Also change the signature to `content: str | None` and use
  `count_tokens(content or "", …)`, because `count_tokens(None)` would crash in tiktoken.
  Also: if a stream errors out, the agent still adds an assistant message with no content.
  `to_dict()` then sends `{"role": "assistant"}` with no `content`, which most APIs reject on the
  next turn. Only add the message if there's text (or tool calls).

### Bug 3: CLI always exited with code 1 (✅ fixed 8 Dec 2026)
- **Where:** [main.py:39](https://github.com/mo171/CodingAgent/blob/9190ba2/main.py#L39) reads `event.data.get("content")`, but
  [agent/events.py:36](https://github.com/mo171/CodingAgent/blob/9190ba2/agent/events.py#L36) stores the key `"response"`.
- **Proof:** `AgentEvent.agent_end('hi').data` → `{'response': 'hi', 'usage': None}`.
- **Effect:** `final_response` is always `None`, so [main.py:61-62](https://github.com/mo171/CodingAgent/blob/9190ba2/main.py#L61-L62) calls `sys.exit(1)`
  after a *successful* run. Scripts and CI would treat every run as a failure.
- **Fix:** `event.data.get("response")`.
- **Lesson:** stringly-typed dict payloads hide typos. Typed event classes would catch this.

---

## Severity 2: the tool layer couldn't work (all fixed)

### Bug 4: `is_binary_file` compared `str` with `bytes` (✅ fixed 8 Dec 2026)
- **Where:** [utils/paths.py:15](https://github.com/mo171/CodingAgent/blob/9190ba2/utils/paths.py#L15), `f"\x00" in chunk`.
- **Proof:** `is_binary_file("main.py")` → `TypeError: a bytes-like object is required, not 'str'`.
  So `ReadFileTool.execute` fails on **every** file (also verified).
- **Fix:** `return b"\x00" in chunk`.

### Bug 5: `success_result` didn't exist (typo in the base class) (✅ fixed 8 Dec 2026)
- **Where:** [tools/base.py:40](https://github.com/mo171/CodingAgent/blob/9190ba2/tools/base.py#L40) defines `sucess_result`; [read_file.py:80](https://github.com/mo171/CodingAgent/blob/9190ba2/tools/builtin/read_file.py#L80)
  and [:122](https://github.com/mo171/CodingAgent/blob/9190ba2/tools/builtin/read_file.py#L122) call `success_result`.
- **Proof:** `hasattr(ToolResult, "success_result")` → `False`, so you'd get `AttributeError`.
- **Fix:** rename it to `success_result` in `tools/base.py`.

### Bug 6: `truncated=` wasn't a `ToolResult` field (✅ fixed 8 Dec 2026)
- **Where:** [read_file.py:124](https://github.com/mo171/CodingAgent/blob/9190ba2/tools/builtin/read_file.py#L124) passes `truncated=truncated` through `**kwargs`.
- **Proof:** `ToolResult.sucess_result("x", truncated=True)` →
  `TypeError: ToolResult.__init__() got an unexpected keyword argument 'truncated'`.
- **Fix:** add `truncated: bool = False` to the `ToolResult` dataclass (the TUI already expects a
  `truncated` flag in `tool_call_complete`).

### Bug 7: `validate_params` validated against `BaseModel`, not the tool's schema (✅ fixed 8 Dec 2026)
- **Where:** [tools/base.py:86](https://github.com/mo171/CodingAgent/blob/9190ba2/tools/base.py#L86), `BaseModel(**params)`.
- **Proof:** `ReadFileTool().validate_params({})` returns
  `['Pydantic models should inherit from BaseModel, BaseModel cannot be instantiated directly ...']`
  for *any* input, even valid input.
- **Fix:** `schema(**params)` (the local variable on line 82).

### Bug 8: `truncate_text` called with the wrong arguments (✅ fixed 8 Dec 2026, using keyword arguments)
- **Where:** [read_file.py:105-109](https://github.com/mo171/CodingAgent/blob/9190ba2/tools/builtin/read_file.py#L105-L109) calls
  `truncate_text(output, self.MAX_OUTPUT_TOKENS, suffix=…)`, but the signature is
  `truncate_text(text, model, max_tokens, …)` ([utils/text.py:26-32](https://github.com/mo171/CodingAgent/blob/9190ba2/utils/text.py#L26-L32)).
- **Proof:** `truncate_text("a "*100, 5, suffix="...")` →
  `TypeError: truncate_text() missing 1 required positional argument: 'max_tokens'`.
  (In `read_file` the 25000 would also be passed as the *model name*.)
- **Fix:** `truncate_text(output, "gpt-4", self.MAX_OUTPUT_TOKENS, suffix=…)`. Even better, use
  keyword arguments (`model=…, max_tokens=…`) so argument order can't bite you.

### Bug 9: `TokenUsage.__add__` typo (✅ fixed 8 Dec 2026)
- **Where:** [client/response.py:29](https://github.com/mo171/CodingAgent/blob/9190ba2/client/response.py#L29), `totaal_tokens=`.
- **Proof:** `TokenUsage(1,1,2) + TokenUsage(1,1,2)` →
  `TypeError: … unexpected keyword argument 'totaal_tokens'. Did you mean 'total_tokens'?`
- **Fix:** `total_tokens=`. Also annotate `-> TokenUsage`.

### Bug 10: the unit test couldn't import (✅ fixed 8 Dec 2026)
- **Where:** [tests/test_llm_client.py:6](https://github.com/mo171/CodingAgent/blob/9190ba2/tests/test_llm_client.py#L6), `from client.response import EventType`.
- **Proof:** `ImportError: cannot import name 'EventType' from 'client.response'`.
- **Fix:** import `StreamEventType` and use `StreamEventType.MESSAGE_COMPLETE` on line 44.
  Run with `python -m unittest tests.test_llm_client` from the repo root.

---

## Severity 3: latent bugs (will bite when you wire up tools)

| # | Where | Problem | Fix |
|---|---|---|---|
| 11 | [agent/agent.py:33](https://github.com/mo171/CodingAgent/blob/9190ba2/agent/agent.py#L33) + [llm_client.py:122-150](https://github.com/mo171/CodingAgent/blob/9190ba2/client/llm_client.py#L122-L150) | Non-streaming mode returns only `MESSAGE_COMPLETE` (with `text_delta`), which the agent ignores, so the reply is lost | Handle `MESSAGE_COMPLETE` with a `text_delta` in the agent, or emit a `TEXT_DELTA` first in `_non_stream_response` |
| 12 | [llm_client.py:38-68](https://github.com/mo171/CodingAgent/blob/9190ba2/client/llm_client.py#L38-L68) | If the stream fails **after** some deltas were yielded, the retry restarts the request and the user sees duplicated text | Track `yielded_any`; only retry if nothing was sent yet |
| 13 | [llm_client.py:49-68](https://github.com/mo171/CodingAgent/blob/9190ba2/client/llm_client.py#L49-L68) | `AuthenticationError` (401), `BadRequestError` (400, for example context too long), `InternalServerError` (500) aren't caught, so you get a raw traceback | Add `except APIStatusError as e:` → yield `ERROR`; retry only 5xx |
| 14 | [llm_client.py:51](https://github.com/mo171/CodingAgent/blob/9190ba2/client/llm_client.py#L51) | Backoff without jitter | `await asyncio.sleep(2**attempt + random.random())` |
| 15 | [llm_client.py:32-37](https://github.com/mo171/CodingAgent/blob/9190ba2/client/llm_client.py#L32-L37) | No `stream_options={"include_usage": True}`, so OpenAI proper never sends usage in streams | Add it to `kwargs` when `stream=True` |
| 16 | [tools/base.py:108](https://github.com/mo171/CodingAgent/blob/9190ba2/tools/base.py#L108) | Return annotation `ToolInvocation \| None` but returns `ToolConfirmation` | Fix the annotation |
| 17 | [ui/tui.py:293](https://github.com/mo171/CodingAgent/blob/9190ba2/ui/tui.py#L293) | `start_line, code = self._extract_read_file_code(output)` can return `None`, which raises `TypeError: cannot unpack` | Check for `None` first and fall back to plain text |
| 18 | [ui/tui.py:536-540](https://github.com/mo171/CodingAgent/blob/9190ba2/ui/tui.py#L536-L540) | `handle_confirmation` reads `.command` and `.diff`, which `ToolConfirmation` doesn't have | Add `command: str \| None = None`, `diff: … = None` fields |
| 19 | [utils/paths.py:4-9](https://github.com/mo171/CodingAgent/blob/9190ba2/utils/paths.py#L4-L9) | No workspace sandbox: `../../secret` or `C:\Windows\…` is allowed, and the relative branch isn't `.resolve()`d | `resolved = (base / path).resolve()`; reject if `not resolved.is_relative_to(base.resolve())` |
| 20a | [ui/tui.py:138-141](https://github.com/mo171/CodingAgent/blob/9190ba2/ui/tui.py#L138-L141) | `_render_args_table` converts only `bool` values to `str`. An int argument (for example `read_file`'s `limit: 2`) raises `rich.errors.NotRenderableError: unable to render int` (verified when wiring tools) | `if not isinstance(value, str): value = str(value)` |
| 20 | [utils/text.py:4-19](https://github.com/mo171/CodingAgent/blob/9190ba2/utils/text.py#L4-L19) | `get_tokenizer` looks up the encoding on every `count_tokens` call; the `if tokenizer:` check is always true (dead `estimate_tokens` path) | `@functools.lru_cache` on `get_tokenizer`; remove the dead branch or use it when tiktoken fails |

## Severity 4: cleanliness

| # | Where | Note |
|---|---|---|
| 21 | [tools/base.py:11-15](https://github.com/mo171/CodingAgent/blob/9190ba2/tools/base.py#L11-L15) | Trailing commas make enum values tuples. Works by accident; remove them |
| 22 | [agent/events.py:47](https://github.com/mo171/CodingAgent/blob/9190ba2/agent/events.py#L47) | Key typo `"detials"` |
| 23 | [main.py:53-58](https://github.com/mo171/CodingAgent/blob/9190ba2/main.py#L53-L58) | Unused `messages` list |
| 24 | [main.py:7](https://github.com/mo171/CodingAgent/blob/9190ba2/main.py#L7), [main.py:2](https://github.com/mo171/CodingAgent/blob/9190ba2/main.py#L2) | Unused imports `LLMClient`, `Any` |
| 25 | [main.py:66](https://github.com/mo171/CodingAgent/blob/9190ba2/main.py#L66) | No `if __name__ == "__main__":` guard |
| 26 | [agent/agent.py:6](https://github.com/mo171/CodingAgent/blob/9190ba2/agent/agent.py#L6) | Duplicate import |
| 27 | [agent/agent.py:28](https://github.com/mo171/CodingAgent/blob/9190ba2/agent/agent.py#L28) | `message` parameter unused |
| 28 | git | `__pycache__/config.cpython-314.pyc` is tracked; run `git rm --cached -r __pycache__` |
| 29 | repo | No `requirements.txt` / `pyproject.toml`. Installed: `openai 3.60.0, rich 15.0.0, click 8.5.1, pydantic 2.14.4, tiktoken 0.14.0, python-dotenv 1.2.4` |

---

## Feature gaps (what's not built yet)

These are the "next features" an interviewer might ask you to build. File 06 has step-by-step exercises.

| Gap | Evidence it's planned |
|---|---|
| Interactive REPL (no prompt → chat loop) | `main.py` does nothing without a prompt; `TUI.show_help` lists `/exit`, `/clear` |
| Real agentic loop with tools | `# "tools":` in `llm_client.py:36`; `_agentic_loop` name; the whole `tools/` package |
| Tool registry | Nothing collects `Tool` instances yet |
| More tools: write_file, edit, shell, grep, glob, list_dir, todos, memory, web_search, web_fetch | Renderers already exist in `TUI.tool_call_complete`; `_ordered_args` lists their params |
| Approval flow | `get_confirmation` + `TUI.handle_confirmation` |
| Token usage display | `TokenUsage` parsed, but dropped by the agent |
| Context budget / compaction | `token_count` stored; `get_compression_prompt()` written |
| Loop detection | `create_loop_breaker_prompt()` written |
| Sessions, checkpoints, `/model`, MCP | Listed in `show_help`; `ToolKind.MCP` |
