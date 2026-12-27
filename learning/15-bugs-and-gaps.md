# 15 · Bugs and gaps

**Everything in sections A to E was fixed, unless it says *open*:** on 15 Dec 2026, B53 to B60 on 19 Dec, and B61 and B62 on 20 Dec. Each bug was first reproduced by
running the real code, then fixed, then covered by a test. The proof that the tests are worth something: more
than 50 of their checks fail on the old code, and none on the new.

Links in this file lead to the code **as it was before the fix**, so you can see each bug in place. Compare with
today's version of the same file.

**How to use this in an interview:** do not hide bugs. Say *"Here is what went wrong, why, how it was proven, and
how it was fixed."* Learn the five in [17](17-revision.md) properly.

## What the bugs teach

| Pattern | Examples | Habit that prevents it |
|---|---|---|
| The happy path works, the edge fails | B2, B12, B42 | Test with ugly input: fragments, nothing, `None` |
| A safety check that says yes when unsure | B4, B6, B7 | Fail closed, and test what is *refused* |
| Copied code, copied bugs | B6, B13 | One function for one job |
| Depends on the operating system | B10, B21, B27 | Name the encoding, the line ending, the shell |
| One wrong word that nothing checks | B14, B28, B34 | Tests and a linter |
| Text treated as code | B17, B25, B47 | Escape it, resolve it, parse it |

---

## A. It stops working

### B1 · Your `.venv` cannot import the `config` folder · fixed
**Symptom:** `ModuleNotFoundError: No module named 'config.config'`
**Cause:** an unrelated PyPI package called `config` (0.5.1) is installed. Your `config/` folder has no
`__init__.py`, so it is a *namespace package*, and an installed regular package always wins over one,
even though your folder is first on the path.
**Fix:** an empty `__init__.py` in every package, so an installed package can no longer hide one. Four missing
packages from `requirements.txt` were installed as well.

### B2 · Tool arguments that arrive in pieces are lost · fixed
**Where:** [`client/llm_client.py:155-178`](https://github.com/mo171/CodingAgent/blob/9c91467/client/llm_client.py#L155-L178)
**Symptom:** with providers that stream arguments in fragments, every tool call fails with
`Parameter 'path': Field required`.
**Cause:** wrong indentation. The code that adds fragments is inside `if idx not in tool_calls:`, so it runs
only for the first one.
**Fix:** move lines 155 to 178 one level (4 spaces) to the left.

### B3 · Tool calls are replayed as Python, not JSON · fixed
**Where:** [`agent/agent.py:88`](https://github.com/mo171/CodingAgent/blob/9c91467/agent/agent.py#L88)
**Symptom:** history contains `{'path': 'a.txt'}` with single quotes.
**Fix:** `import json`, and `json.dumps(tc.arguments)` in place of `str(tc.arguments)`.

### B8 · A made-up tool name crashes the program · fixed
**Where:** [`main.py:66-74`](https://github.com/mo171/CodingAgent/blob/9c91467/main.py#L66-L74)
**Cause:** when the tool is missing, the code sets `None` and then uses `tool.kind` anyway.
**Why it is likely:** the system prompt recommends `apply_patch` ([`prompts/system.py:158`](https://github.com/mo171/CodingAgent/blob/9c91467/prompts/system.py#L158)), which is not
registered.
**Fix:** `return tool.kind.value if tool else None`. `apply_patch` was also removed from the prompt, and the unused file
`apply_patch.py`, which belonged to another project, was deleted.

### B9 · Numbers as arguments crash the screen · fixed
**Where:** [`ui/tui.py:124`](https://github.com/mo171/CodingAgent/blob/9c91467/ui/tui.py#L124)
**Symptom:** `read_file` with `limit=2`, or `shell` with a `timeout`: `unable to render int`.
**Fix:** `Text(str(value))`, which also fixes B47.

### B12 · Crash when cache details are missing · fixed
**Where:** [`client/llm_client.py:126`](https://github.com/mo171/CodingAgent/blob/9c91467/client/llm_client.py#L126) and [`client/llm_client.py:226`](https://github.com/mo171/CodingAgent/blob/9c91467/client/llm_client.py#L226)
**Cause:** `prompt_tokens_details` is optional, and some providers send `None`.
**Fix:**
```python
def _cached_tokens(usage) -> int:
    details = getattr(usage, "prompt_tokens_details", None)
    return (details.cached_tokens or 0) if details else 0
```

### B13 · `/restore` crashes at the end · fixed
**Where:** [`main.py:304`](https://github.com/mo171/CodingAgent/blob/9c91467/main.py#L304)
**Cause:** it prints `checkpoint_id`, which is set only in the `/checkpoint` branch.
**Fix:** print `cmd_args`.

### B26 · Reading past the end of a file crashes the screen · fixed
**Where:** [`ui/tui.py:279`](https://github.com/mo171/CodingAgent/blob/9c91467/ui/tui.py#L279)
**Cause:** `_extract_read_file_code` can return `None`, and the code unpacks it.
**Fix:**
```python
parsed = self._extract_read_file_code(output)
if primary_path and parsed:
    start_line, code = parsed
```

### B30 · A broken config crashes twice · fixed
**Where:** [`main.py:326-329`](https://github.com/mo171/CodingAgent/blob/9c91467/main.py#L326-L329). After printing the error, the code goes on to use `config`, which was never
set. **Fix:** `sys.exit(1)` inside the `except`.

---

## B. It is unsafe

Full explanation in [13](13-safety-and-approval.md).

| Bug | Problem | Where it was | Fix |
|---|---|---|---|
| **B4** | Unknown shell commands ran without asking | [`safety/approval.py:133-136`](https://github.com/mo171/CodingAgent/blob/9c91467/safety/approval.py#L133-L136) | Return the decision |
| **B5** | `/approval` had no effect | [`main.py:156`](https://github.com/mo171/CodingAgent/blob/9c91467/main.py#L156) | Tell the running approval manager too |
| **B6** | Nobody to ask meant yes: one-shot mode, subagents, after `/resume` | [`safety/approval.py:157`](https://github.com/mo171/CodingAgent/blob/9c91467/safety/approval.py#L157) | Refuse by default. Pass the callback to new sessions and subagents |
| **B7** | `allowed_tools` hid tools but did not forbid them | [`tools/registry.py:76`](https://github.com/mo171/CodingAgent/blob/9c91467/tools/registry.py#L76) | Check it in `invoke` |
| **B17** | `../` escaped the folder check | [`utils/paths.py:9`](https://github.com/mo171/CodingAgent/blob/9c91467/utils/paths.py#L9) | Resolve after joining |
| **B23** | MCP servers received the key for the language model | [`tools/mcp/client.py:48`](https://github.com/mo171/CodingAgent/blob/9c91467/tools/mcp/client.py#L48) | Remove it. *Open by choice:* hooks still see it, and cannot block (recipe in [11](11-hooks.md)) |
| **B25** | The safe and dangerous lists were easy to get around | [`safety/approval.py:27-73`](https://github.com/mo171/CodingAgent/blob/9c91467/safety/approval.py#L27-L73) | Check every part of a command. *Open:* a sandbox |

---

## C. It gives wrong results

### B10 · One emoji erases all saved memory on Windows · fixed
**Where:** [`tools/builtin/memory.py:44`](https://github.com/mo171/CodingAgent/blob/9c91467/tools/builtin/memory.py#L44)
**Cause:** no encoding is given, so Windows uses cp1252. The file is emptied, then writing fails.
**Fix:** write to a temporary file with `encoding="utf-8"`, then `replace`. Code in [08](08-memory.md).

### B11 · Files over 25,000 tokens cannot be read · fixed
**Where:** [`tools/builtin/read_file.py:105-109`](https://github.com/mo171/CodingAgent/blob/9c91467/tools/builtin/read_file.py#L105-L109)
**Symptom:** `truncate_text() missing 1 required positional argument: 'max_tokens'`
**Fix:** pass the model: `truncate_text(output, self.config.model_name, self.MAX_OUTPUT_TOKENS, suffix=…)`.

### B14 · Temperature does nothing · fixed
**Where:** [`config/config.py:148`](https://github.com/mo171/CodingAgent/blob/9c91467/config/config.py#L148), [`client/llm_client.py:63`](https://github.com/mo171/CodingAgent/blob/9c91467/client/llm_client.py#L63)
**Symptom:** `/config` shows the model's name as the temperature, and the value is never sent.
**Fix:** `@temperature.setter`, and add it to `kwargs`.

### B15 · Summarising may never start · fixed
**Where:** [`client/llm_client.py:63`](https://github.com/mo171/CodingAgent/blob/9c91467/client/llm_client.py#L63)
**Cause:** usage is not requested, so `_latest_usage` can stay at 0.
**Fix:** `if stream: kwargs["stream_options"] = {"include_usage": True}`.

### B16 · Summarising loses your newest question · fixed
**Where:** [`agent/agent.py:45`](https://github.com/mo171/CodingAgent/blob/9c91467/agent/agent.py#L45), [`context/manager.py:124`](https://github.com/mo171/CodingAgent/blob/9c91467/context/manager.py#L124)
**Cause:** your message is added first, then the whole history, including it, becomes a summary.
**Fix:** keep the last user message. Code in [07](07-context-engineering.md).

### B18 · `grep` fails outside the folder and has no size limit · fixed
**Where:** [`tools/builtin/grep.py:69`](https://github.com/mo171/CodingAgent/blob/9c91467/tools/builtin/grep.py#L69)
**Fix:** `display_path_rel_to_cwd(str(file_path), invocation.cwd)`. For size, it stops after 500 matches and
says so.

### B19 · After an API error, the history is damaged · fixed
**Where:** [`agent/agent.py:72-96`](https://github.com/mo171/CodingAgent/blob/9c91467/agent/agent.py#L72-L96)
**Symptom:** an empty `{"role": "assistant"}` is stored.
**Fix:** `return` after yielding the error, and keep only text that was really shown.

### B20 · A retry repeats text · fixed
**Where:** [`client/llm_client.py:73-101`](https://github.com/mo171/CodingAgent/blob/9c91467/client/llm_client.py#L73-L101)
**Symptom:** `Hello Hello world` after a dropped connection.
**Fix:** remember whether anything was yielded. If so, emit an error and do not retry.

### B21 · Double quotes break shell commands on Windows · fixed
**Where:** [`tools/builtin/shell.py:91-103`](https://github.com/mo171/CodingAgent/blob/9c91467/tools/builtin/shell.py#L91-L103)
**Cause:** Python escapes quotes for a list of arguments, and `cmd.exe` does not understand that style.
**Fix:** `asyncio.create_subprocess_shell(params.command, …)` on Windows only. Elsewhere `bash` is still used.

### B22 · `on_error` never fires, and `after_agent` fails without an answer · fixed
**Where:** [`agent/agent.py:72`](https://github.com/mo171/CodingAgent/blob/9c91467/agent/agent.py#L72), [`hooks/hook_system.py:103`](https://github.com/mo171/CodingAgent/blob/9c91467/hooks/hook_system.py#L103). Fixes in [11](11-hooks.md).

### B24 · `web_search` ignores `max_results` and blocks · fixed
**Where:** [`tools/builtin/web_search.py:26`](https://github.com/mo171/CodingAgent/blob/9c91467/tools/builtin/web_search.py#L26)
**Fix:** `await asyncio.to_thread(DDGS().text, params.query, max_results=params.max_results, …)`.

### B27 · Editing changes line endings on Windows · fixed
**Where:** [`tools/builtin/edit_file.py:156`](https://github.com/mo171/CodingAgent/blob/9c91467/tools/builtin/edit_file.py#L156), [`tools/builtin/write_file.py:90`](https://github.com/mo171/CodingAgent/blob/9c91467/tools/builtin/write_file.py#L90)
**Symptom:** a file with `\n` endings comes out with `\r\n`, so git shows every line as changed.
**Fix:** detect the original ending and write with the same one.

### B38 · Modern HTTP MCP servers do not connect · fixed
**Where:** [`tools/mcp/client.py:59`](https://github.com/mo171/CodingAgent/blob/9c91467/tools/mcp/client.py#L59). Fix in [10](10-mcp.md).

---

## D. Found while fixing the others

| Bug | Problem | Fix |
|---|---|---|
| **B42** | A tool with no output, such as `mkdir x`, sent a message **without content**, which the API rejects | `(no output)`, and tool messages always carry content |
| **B43** | Ctrl+C ended the whole program | It cancels only the current request. Open tool calls get an answer, so the history stays valid |
| **B44** | Text such as `<\|endoftext\|>` in a file or message crashed the program | Token counting treats it as ordinary text |
| **B45** | With a relative `--cwd`, every new file looked like it was outside the folder | `cwd` is always absolute |
| **B46** | Editing a folder, or a file that is not UTF-8, crashed the program | Failing to prepare an action is now an error result |
| **B47** | A regex such as `[/a-z]+`, or an API error with brackets, crashed the screen | Outside text is never read as styling |
| **B48** | Broken JSON was ignored by tools whose arguments are all optional, so they ran anyway | Such a call is refused with an explanation |
| **B49** | After a timeout, the real command kept running in the background | The whole process tree is stopped |
| **B50** | After `/clear`, the context still counted as full | The last usage is forgotten too |
| **B51** | One damaged file made `/sessions` crash | It is skipped with a warning |
| **B52** | A subagent could have more tools than its parent, and a hanging one was never stopped | Intersection of both lists, and a real time limit |

### The fixes needed fixing too
A second review compared old and new behaviour action by action. It found three things that the *fixes* had made
worse, although every test passed:
- Parallel tool calls from providers that leave out the index were merged into one broken call.
- `cd src && ls` suddenly needed approval.
- New files with Windows line endings lost them.

**The lesson:** passing tests prove only what they test. After a big change, run the same actions on the old and
the new version, and explain every difference.

### Found while building code search (19 Dec 2026)
Links would not help here: the code is gone. `git show 5f0231f` and `git show 768277e` contain the fixes.

| Bug | Problem | Fix |
|---|---|---|
| **B53** | `grep` read only the first 500 files, and "no matches" sounded like "it does not exist" | All files of the project, and a note if there are too many |
| **B54** | `grep` stopped after 500 matches. In a project with two halves, the second one never appeared | Search everything, then show the best |
| **B55** | `grep` ignored `.gitignore`. One search returned 28,000 tokens, mostly built files | One list of files, from git ([`utils/files.py`](../utils/files.py)) |
| **B56** | `grep` sent lines of `.env` files to the model | Only the number of matches is shown |
| **B57** | Long shell output was cut at the end, where the error is. Errors were sent twice | Cut the middle, send once |
| **B58** | MCP and custom tools could fill the whole context | At most 150,000 characters for any tool |
| **B59** | Nothing was pruned during the first request, however long. Without that rule, results could be cleared *before* the model had read them | Prune always, but never what comes after the last answer |
| **B60** | Subagents started MCP servers that they were not allowed to use | Only the allowed ones |
| **B61** | When a model was down, the agent only said "Provider returned error". The reason was in a part of the error nobody read | Show what the provider said. This also starts the fallback for `stream_options` when only the details name it |
| **B62** | `grep` listed further files by name only. For a vague question, the model opened ten files to find one function | Name the two best functions of each listed file |
| **B63** | Asked how the project does something, the model described functions that only tests call | The prompt says to `grep` a function's name before saying how the project uses it |

### Found while building the safety net (22 Dec 2026)

| Bug | Problem | Fix |
|---|---|---|
| **B64** | In a project with a submodule that was never downloaded, `grep` and `glob` ran for 20 seconds and failed: in the empty folder git answers for the project around it, so the search went in circles | Only enter a folder that is a repository of its own ([`utils/files.py`](../utils/files.py)) |

### Fixed by giving the run one place that decides (22 Dec 2026)

| Bug | Problem |
|---|---|
| **B65** | A reply that was cut off, or empty, counted as the finished answer |
| **B66** | An error inside the stream ended the run, although nothing had been shown and a new try would have worked |
| **B67** | The same failing call could go on until `max_turns`. One different sentence before each call even hid the warning |
| **B68** | A subagent that timed out was reported as a success, and a failed run ended with exit code 0 |
| **B69** | After Ctrl+C, tools that had already finished were reported as interrupted |

The first idea would have been five small patches. The cause was one: the loop could end in several places, and none
of them had to say why. See [05](05-agent-and-react-loop.md).

### Fixed by a log that is only added to (22 Dec 2026)

| Bug | Problem |
|---|---|
| **B70** | A large tool result was not counted until the next reply. 23,000 tokens went into a window of 10,000 |
| **B71** | Compaction dropped results the model had not read. The same rule as B59, which had been fixed for pruning only |
| **B72** | The end of a request longer than 1,500 characters was lost in a summary |
| **B73** | After a loop warning, compaction kept the warning as "the user's message" and dropped the real one |
| **B74** | A summary that failed was paid for again on every turn |
| **B75** | A request refused as too long ended the run |
| **B76** | `read_file` cut a long file at the end without saying where to go on |

See [07](07-context-engineering.md).

### Fixed by one door to files and commands (22 Dec 2026)

| Bug | Problem |
|---|---|
| **B77** | A command that timed out lost all its output, also the failing test it had already printed |
| **B78** | The prompt said "PowerShell/cmd.exe" on Windows and named your own shell elsewhere. Neither was the one that ran |
| **B79** | A file could be changed without having been read, and what you typed meanwhile was overwritten |
| **B80** | An edit that left a syntax error looked like a plain success |
| **B81** | `AGENTS.md` in a subfolder never reached the model |
| **B82** | With `edit`, the question showed one replacement even if the text stood there several times. The edit then failed |
| **B83** | A command that started a server blocked until the server ended. In many versions of Python `process.wait()` also waits for everybody who holds the output |

See [06](06-tools.md).

### Fixed by one gate for every tool call (22 Dec 2026)

| Bug | Problem |
|---|---|
| **B84** | A tool that did not state its kind counted as harmless. A custom tool could write anywhere without a question |
| **B85** | Opening a folder ran the Python files in its `.ai-agent/tools`, before you typed anything |
| **B86** | Files outside the project, and `.env`, were read without a question, in `read_file` and in the shell |
| **B87** | The exit code of a hook was thrown away, so nothing could be blocked |
| **B88** | Two lists of forbidden commands, neither of which knew the Windows ones |
| **B89** | The test for B84 used a tool that could not run at all. It was "open" for the wrong reason. **An expected failure must fail for the expected reason** |

See [13](13-safety-and-approval.md).

### Fixed by looking at the evidence (23 Dec 2026)

| Bug | Problem |
|---|---|
| **B90** | "Fixed and verified", right after an edit that broke the file, was accepted as the end |
| **B91** | Found by the random runs while fixing B90: on the last allowed turn, asking for proof left no turn for the answer. The work was done and reported as stopped |

See [05](05-agent-and-react-loop.md), Part 4b.

**B59 is the one to tell:** the first plan for fixing it would have been worse than the bug. That was caught by asking who has read a message, not how old it is.

## E. Small things

| Bug | Where | Problem |
|---|---|---|
| B28 | [`config/config.py:66`](https://github.com/mo171/CodingAgent/blob/9c91467/config/config.py#L66) | `auto-edut` |
| B29 | [`config/loader.py:44`](https://github.com/mo171/CodingAgent/blob/9c91467/config/loader.py#L44) and [`config/loader.py:47`](https://github.com/mo171/CodingAgent/blob/9c91467/config/loader.py#L47) | Missing `f` before the strings |
| B31 | [`context/manager.py:77`](https://github.com/mo171/CodingAgent/blob/9c91467/context/manager.py#L77) | Tool calls are not counted: 5,000 words measured 0 tokens |
| B32 | [`tools/subagents.py:36`](https://github.com/mo171/CodingAgent/blob/9c91467/tools/subagents.py#L36) | Descriptions start with `subagent_` |
| B33 | [`tools/registry.py:21`](https://github.com/mo171/CodingAgent/blob/9c91467/tools/registry.py#L21) | `/stats` counts MCP tools, not servers |
| B34 | [`tools/registry.py:137-140`](https://github.com/mo171/CodingAgent/blob/9c91467/tools/registry.py#L137-L140) | A set where a dictionary was meant |
| B35 | [`main.py:126`](https://github.com/mo171/CodingAgent/blob/9c91467/main.py#L126) | `/model` and others lower-case their argument, so `Qwen/Qwen3-Coder` becomes `qwen/qwen3-coder`. `/checkpoints` does not exist. `/checkpoint` ignores a name |
| B36 | several | Dead code: `apply_patch.py`, `glob.py`'s `_find_files`, the tool list in `_non_stream_response`. *Open:* the setting `debug` does nothing |
| B37 | [`tools/discovery.py:22`](https://github.com/mo171/CodingAgent/blob/9c91467/tools/discovery.py#L22) and [`tools/discovery.py:65`](https://github.com/mo171/CodingAgent/blob/9c91467/tools/discovery.py#L65) | Returns an exception where it should raise it, and hides all errors |
| B39 | [`main.py:348`](https://github.com/mo171/CodingAgent/blob/9c91467/main.py#L348) | No `if __name__ == "__main__":`, so importing `main` runs it |
| B40 | [`.ai-agent/tools/test_tool.py:13`](https://github.com/mo171/CodingAgent/blob/9c91467/.ai-agent/tools/test_tool.py#L13) | Mentioned `.unified_agent`, a name from another project |
| B41 | [`config/loader.py:14`](https://github.com/mo171/CodingAgent/blob/9c91467/config/loader.py#L14) | Reads `AGENT.MD`, while the prompt describes `AGENTS.md` |
| B92 | `workspace/checks.py` | Found by the first real run. A passing syntax check (`py_compile`) made the work "verified", although every edit is checked for syntax anyway |
| B93 | `workspace/checks.py` | In `git stash && pytest` the stash failed and pytest never ran, but the harness said that the check failed |
| B94 | `agent/evidence.py` | The note about a failed check came twice, although the model had answered that the failure is not its own. It then began to change code that nobody asked about |
| B95 | `workspace/command.py` | `cmd.exe` runs only the first line of a command. A `python -c` script of several lines did nothing and ended with 0. That happened 104 times in 81 eval trials, and counted as proof. Now Git Bash runs commands on Windows, and `cmd.exe` refuses such a command |
| B96 | `safety/commands.py` | The rules read the text of a command, not what bash makes of it. `cat .e\nv`, `cat .e*` and `cd && cat .ssh/x` read secrets without a question, and `sort -uo a b` wrote a file |
| B97 | `workspace/match.py` | An edit whose lines each had one space too little was refused, again and again. Two runs ended that way |
| B98 | `safety/approval.py`, `tools/registry.py` | "User rejected the operation" said neither why it matters nor what is possible instead, and the user was asked the same again and again. 89 refusals in 81 eval trials, and two runs ended that way although the work was done |
| B99 | `agent/run.py` | A run that was stopped by a limit ended without a word about what was done |
| B100 | `agent/evidence.py` | The verdict "verified" pointed the wrong way, see [05](05-agent-and-react-loop.md), Part 4b. Replaced by the facts. This ends B92 to B94 as well |
| B101 | `main.py` | `/resume` and `/restore` left the scratch folder of the old session behind |
| B102 | `agent/run.py` | Ctrl+C was ignored if the running tool finished at that very moment: the run just went on |
| B103 | `main.py` | `/clear` kept the to-do list, so the next conversation was asked about the to-dos of the old one |
| B104 | `workspace/command.py` | On Windows, 7 of 186 commands that were stopped soon after their start went on anyway, also after a timeout or Ctrl+C. `taskkill /T` lists the children first, and one that starts in between escapes. A job object holds all of them |
| B105 | `workspace/command.py` | A server started with `&` and its output in a file went on after the agent had ended, and nobody was told |
| B106 | `tools/check_case.py` | A fix within the same second and with the same length was not seen by the final check: Python ran its compiled file of the old code. Found by CI on Linux, hidden on the computer of the developer by `PYTHONDONTWRITEBYTECODE` |

---

## What is still missing (open)

| Gap | Why it matters | Where to start |
|---|---|---|
| A sandbox | Safety depends on text patterns | Run `shell` in a container |
| Spending limit | `max_turns = 100` can be expensive | `total_usage` in the loop |
| Autosave | Closing loses the conversation | `run_interactive` |
| Evaluation with a real model | 30 tasks are ready and proven, but a free model has finished only 2 of them so far: 50 requests a day are not enough. For search, a model has answered 11 of 20 prompts, and the line added for B63 is not yet tested | `evals/run_tasks.py` for whole tasks, `evals/run_tool_choice.py` for search |
| Tests on macOS | The suite passes on Windows (Python 3.14) and Linux (3.10 and 3.13). Nobody has run it on a Mac | Run `python -m unittest` there once |

---

## Be ready for: "Did you write all of this?"
Much of the tool suite arrived in one commit (`3b3ccba`), and older versions contain the name of another project,
`unified_agent`. Git history keeps that, even though the files are gone. A careful interviewer may ask.

Say what is true, first and without excuses. If you followed a course, adapted code, or used an AI assistant for
part of it, say so. Then show what you *understand*: explain a bug, break a test on purpose, add a tool live. *"I
worked from a reference to learn the architecture, used AI help to find and fix bugs, and I can explain any
line"* is a strong answer, as long as the last part is true. Making it true is what this course is for.
