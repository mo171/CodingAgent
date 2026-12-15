# 15 · Bugs and gaps

Every item marked **verified** was reproduced by running the real code on 15 Dec 2026. Every fix marked
**tested** was applied to a copy of the repo and checked. **Nothing in your source was changed.** Fixing
these yourself is the best practice you can get.

**How to use this in an interview:** do not hide bugs. Say *"I tested it and found this, here is why it
happens, and here is the fix."* That is what senior engineers sound like.

---

## Fix these first

| Order | Bug | Why first |
|---|---|---|
| 1 | B1 | The app does not start |
| 2 | B2, B3 | Tool calls fail on some providers |
| 3 | B4, B6 | Commands and edits run without asking |
| 4 | B8, B9 | Normal use crashes the program |
| 5 | B10 | Loses your data |

---

## A. It stops working

### B1 · Your `.venv` cannot import the `config` folder · verified, fix tested
**Symptom:** `ModuleNotFoundError: No module named 'config.config'`
**Cause:** an unrelated PyPI package called `config` (0.5.1) is installed. Your `config/` folder has no
`__init__.py`, so it is a *namespace package*, and an installed regular package always wins over one,
even though your folder is first on the path.
**Fix:** `pip uninstall config`, or add an empty `config/__init__.py`. Doing both protects anyone who clones
the repo. Then run `pip install -r requirements.txt`: four packages are missing as well.

### B2 · Tool arguments that arrive in pieces are lost · verified, fix tested
**Where:** [`client/llm_client.py:155-178`](../client/llm_client.py#L155-L178)
**Symptom:** with providers that stream arguments in fragments, every tool call fails with
`Parameter 'path': Field required`.
**Cause:** wrong indentation. The code that adds fragments is inside `if idx not in tool_calls:`, so it runs
only for the first one.
**Fix:** move lines 155 to 178 one level (4 spaces) to the left.

### B3 · Tool calls are replayed as Python, not JSON · verified, fix tested
**Where:** [`agent/agent.py:88`](../agent/agent.py#L88)
**Symptom:** history contains `{'path': 'a.txt'}` with single quotes.
**Fix:** `import json`, and `json.dumps(tc.arguments)` in place of `str(tc.arguments)`.

### B8 · A made-up tool name crashes the program · verified, fix tested
**Where:** [`main.py:66-74`](../main.py#L66-L74)
**Cause:** when the tool is missing, the code sets `None` and then uses `tool.kind` anyway.
**Why it is likely:** the system prompt recommends `apply_patch` ([`prompts/system.py:158`](../prompts/system.py#L158)), which is not
registered.
**Fix:** `return tool.kind.value if tool else None`. Also remove `apply_patch` from the prompt.

### B9 · Numbers as arguments crash the screen · verified, fix tested
**Where:** [`ui/tui.py:124`](../ui/tui.py#L124)
**Symptom:** `read_file` with `limit=2`, or `shell` with a `timeout`: `unable to render int`.
**Fix:** `if not isinstance(value, str): value = str(value)`.

### B12 · Crash when cache details are missing · verified, fix tested
**Where:** [`client/llm_client.py:126`](../client/llm_client.py#L126) and [`client/llm_client.py:226`](../client/llm_client.py#L226)
**Cause:** `prompt_tokens_details` is optional, and some providers send `None`.
**Fix:**
```python
def _cached_tokens(usage) -> int:
    details = getattr(usage, "prompt_tokens_details", None)
    return (details.cached_tokens or 0) if details else 0
```

### B13 · `/restore` crashes at the end · verified, fix tested
**Where:** [`main.py:304`](../main.py#L304)
**Cause:** it prints `checkpoint_id`, which is set only in the `/checkpoint` branch.
**Fix:** print `cmd_args`.

### B26 · Reading past the end of a file crashes the screen · verified, fix tested
**Where:** [`ui/tui.py:279`](../ui/tui.py#L279)
**Cause:** `_extract_read_file_code` can return `None`, and the code unpacks it.
**Fix:**
```python
parsed = self._extract_read_file_code(output)
if primary_path and parsed:
    start_line, code = parsed
```

### B30 · A broken config crashes twice · verified
**Where:** [`main.py:326-329`](../main.py#L326-L329). After printing the error, the code goes on to use `config`, which was never
set. **Fix:** `sys.exit(1)` inside the `except`.

---

## B. It is unsafe

Full explanation in [13](13-safety-and-approval.md).

| Bug | Problem | Where | Fix (tested) |
|---|---|---|---|
| **B4** | Unknown shell commands run without asking | [`safety/approval.py:133-136`](../safety/approval.py#L133-L136) | `return self._assess_command_safety(context.command)` |
| **B5** | `/approval` has no effect | [`main.py:156`](../main.py#L156) | Also set `self.agent.session.approval_manager.approval_policy` |
| **B6** | No person to ask means yes: one-shot mode, subagents, after `/resume` | [`safety/approval.py:157`](../safety/approval.py#L157), [`main.py:219`](../main.py#L219), [`main.py:273`](../main.py#L273) | Refuse by default, and pass the callback to the new session |
| **B7** | `allowed_tools` hides tools but does not forbid them | [`tools/registry.py:76`](../tools/registry.py#L76) | Check it in `invoke` |
| **B17** | `../` escapes the folder check | [`utils/paths.py:9`](../utils/paths.py#L9) | `.resolve()` the joined path |
| **B23** | A `before_tool` hook cannot block, and hooks and MCP servers receive your API key | [`hooks/hook_system.py:69`](../hooks/hook_system.py#L69), [`tools/mcp/client.py:48`](../tools/mcp/client.py#L48) | Exit code 2 blocks: recipe in [11](11-hooks.md). Filter the environment |
| **B25** | The safe and dangerous lists are easy to get around | [`safety/approval.py:27-73`](../safety/approval.py#L27-L73) | Refuse chained commands. Use a sandbox. *Not fixed* |

---

## C. It gives wrong results

### B10 · One emoji erases all saved memory on Windows · verified, fix tested
**Where:** [`tools/builtin/memory.py:44`](../tools/builtin/memory.py#L44)
**Cause:** no encoding is given, so Windows uses cp1252. The file is emptied, then writing fails.
**Fix:** write to a temporary file with `encoding="utf-8"`, then `replace`. Code in [08](08-memory.md).

### B11 · Files over 25,000 tokens cannot be read · verified, fix tested
**Where:** [`tools/builtin/read_file.py:105-109`](../tools/builtin/read_file.py#L105-L109)
**Symptom:** `truncate_text() missing 1 required positional argument: 'max_tokens'`
**Fix:** pass the model: `truncate_text(output, self.config.model_name, self.MAX_OUTPUT_TOKENS, suffix=…)`.
Apply B26 as well, because the cut-off note does not match the screen's pattern.

### B14 · Temperature does nothing · verified, fix tested
**Where:** [`config/config.py:148`](../config/config.py#L148), [`client/llm_client.py:63`](../client/llm_client.py#L63)
**Symptom:** `/config` shows the model's name as the temperature, and the value is never sent.
**Fix:** `@temperature.setter`, and add it to `kwargs`.

### B15 · Summarising may never start · verified, fix tested
**Where:** [`client/llm_client.py:63`](../client/llm_client.py#L63)
**Cause:** usage is not requested, so `_latest_usage` can stay at 0.
**Fix:** `if stream: kwargs["stream_options"] = {"include_usage": True}`.

### B16 · Summarising loses your newest question · verified, fix tested
**Where:** [`agent/agent.py:45`](../agent/agent.py#L45), [`context/manager.py:124`](../context/manager.py#L124)
**Cause:** your message is added first, then the whole history, including it, becomes a summary.
**Fix:** keep the last user message. Code in [07](07-context-engineering.md).

### B18 · `grep` fails outside the folder and has no size limit · verified, first part fixed and tested
**Where:** [`tools/builtin/grep.py:69`](../tools/builtin/grep.py#L69)
**Fix:** `display_path_rel_to_cwd(str(file_path), invocation.cwd)`. For size, stop after about 500 matches
and say so.

### B19 · After an API error, the history is damaged · verified, fix tested
**Where:** [`agent/agent.py:72-96`](../agent/agent.py#L72-L96)
**Symptom:** an empty `{"role": "assistant"}` is stored.
**Fix:** `return` after yielding the error.

### B20 · A retry repeats text · verified
**Where:** [`client/llm_client.py:73-101`](../client/llm_client.py#L73-L101)
**Symptom:** `Hello Hello world` after a dropped connection.
**Fix:** remember whether anything was yielded. If so, emit an error and do not retry.

### B21 · Double quotes break shell commands on Windows · verified, fix tested
**Where:** [`tools/builtin/shell.py:91-103`](../tools/builtin/shell.py#L91-L103)
**Cause:** Python escapes quotes for a list of arguments, and `cmd.exe` does not understand that style.
**Fix:** `asyncio.create_subprocess_shell(params.command, …)`.

### B22 · `on_error` never fires, and `after_agent` fails without an answer · verified, fix tested
**Where:** [`agent/agent.py:72`](../agent/agent.py#L72), [`hooks/hook_system.py:103`](../hooks/hook_system.py#L103). Fixes in [11](11-hooks.md).

### B24 · `web_search` ignores `max_results` and blocks · verified, fix tested
**Where:** [`tools/builtin/web_search.py:26`](../tools/builtin/web_search.py#L26)
**Fix:** `await asyncio.to_thread(DDGS().text, params.query, max_results=params.max_results, …)`.

### B27 · Editing changes line endings on Windows · verified
**Where:** [`tools/builtin/edit_file.py:156`](../tools/builtin/edit_file.py#L156), [`tools/builtin/write_file.py:90`](../tools/builtin/write_file.py#L90)
**Symptom:** a file with `\n` endings comes out with `\r\n`, so git shows every line as changed.
**Fix:** detect the original ending, and write with `newline=""`.

### B38 · Modern HTTP MCP servers do not connect · verified, fix tested
**Where:** [`tools/mcp/client.py:59`](../tools/mcp/client.py#L59). Fix in [10](10-mcp.md).

---

## D. Small things

| Bug | Where | Problem |
|---|---|---|
| B28 | [`config/config.py:66`](../config/config.py#L66) | `auto-edut` |
| B29 | [`config/loader.py:44`](../config/loader.py#L44) and [`config/loader.py:47`](../config/loader.py#L47) | Missing `f` before the strings |
| B31 | [`context/manager.py:77`](../context/manager.py#L77) | Tool calls are not counted: 5,000 words measured 0 tokens |
| B32 | [`tools/subagents.py:36`](../tools/subagents.py#L36) | Descriptions start with `subagent_` |
| B33 | [`tools/registry.py:21`](../tools/registry.py#L21) | `/stats` counts MCP tools, not servers |
| B34 | [`tools/registry.py:137-140`](../tools/registry.py#L137-L140) | A set where a dictionary was meant |
| B35 | [`main.py:126`](../main.py#L126) | `/model` and others lower-case their argument, so `Qwen/Qwen3-Coder` becomes `qwen/qwen3-coder`. `/checkpoints` does not exist. `/checkpoint` ignores a name |
| B36 | several | Dead code: `apply_patch.py`, `glob.py`'s `_find_files`, the tool list in `_non_stream_response`, `estimate_tokens`, `debug` |
| B37 | [`tools/discovery.py:22`](../tools/discovery.py#L22) and [`tools/discovery.py:65`](../tools/discovery.py#L65) | Returns an exception where it should raise it, and hides all errors |
| B39 | [`main.py:348`](../main.py#L348) | No `if __name__ == "__main__":`, so importing `main` runs it |
| B40 | [`.ai-agent/tools/test_tool.py:13`](../.ai-agent/tools/test_tool.py#L13) | Mentions `.unified_agent`, an old name |
| B41 | [`config/loader.py:14`](../config/loader.py#L14) | Reads `AGENT.MD`, while the prompt describes `AGENTS.md` |

---

## What is missing

| Gap | Why it matters | Where to start |
|---|---|---|
| **Tests** | The one old test is gone. Nothing protects the code | A fake client, as in [16](16-interview-drills.md), Exercise 1 |
| A sandbox | Safety depends on text patterns | Run `shell` in a container |
| Parallel tools | Slower than it could be | Recipe in [05](05-agent-and-react-loop.md) |
| Spending limit | `max_turns = 100` can be expensive | `total_usage` in the loop |
| Autosave | Closing loses the conversation | `run_interactive` |
| Evaluation | No way to know if a change helped | A set of tasks with automatic checks |
| Logging | Errors inside tools are hard to see | Write each event to a JSONL file |

---

## Where the README is ahead of the code

| It says | Today |
|---|---|
| "Mutating actions ask for approval by default" | Only overwriting, or writing outside the folder |
| Hooks "on error" | Never fires |
| MCP "over stdio or HTTP/SSE" | stdio and the old SSE only |
| `/checkpoints` | Missing |
| "actively building" and 11 tools | True |

An interviewer may read your README first. Fix the code or the sentence.

## Be ready for: "Did you write all of this?"
The repo contains traces of another project: [`apply_patch.py:10`](../apply_patch.py#L10) imports from `unified_agent`,
`test_tool.py` mentions `.unified_agent`, and much of the tool suite arrived in one commit (`3b3ccba`). A
careful interviewer will notice. If you followed a course or adapted existing code, say so first, then show
what is yours: *"I started from a reference implementation to learn the architecture. Then I tested it,
found these problems, and fixed them."* Delete `apply_patch.py` or port it properly. An honest answer with
real bug fixes is far stronger than a claim that one import line can disprove.
