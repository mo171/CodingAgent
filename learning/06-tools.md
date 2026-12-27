# 06 · Tools

This is the course to know best. Tools are what turn a model into an agent, and this repo's tool
system is its strongest piece of design.

**You will learn:** what a tool is to a model, why `base.py`, `registry.py` and `discovery.py` each
exist, how one tool call travels through every layer, what all 12 tools do, and how to add your own.

---

## Part 1: The idea

### A tool is a contract between two very different parties

| Side | Reads | Is |
|---|---|---|
| The model | a **name**, a **description**, a **parameter schema** | Guessing, from text |
| Your program | a **function** to run | Exact |

The model never sees your Python. It sees a small piece of JSON and decides, from words alone, when to
use the tool and how to fill it in. So the description is not documentation. **It is a prompt.**

### What makes a good tool
1. **A clear name and purpose.** If a person cannot tell which of two tools to use, neither can a model.
2. **Few, well-described parameters** with sensible defaults.
3. **Output that fits the window.** Limits, paging, and a note when something was cut.
4. **Errors that teach.** "Not found" is weak. "old_string found 3 times: add context or set
   replace_all" tells the model its next move.
5. **No overlap.** More tools is not better. Every schema costs tokens on every call. The 15 schemas
   here (12 tools, 2 subagents) measure about 2,400 tokens.

---

## Part 2: Why each file exists

Imagine an airport.

| File | Airport role | The question it answers | Without it |
|---|---|---|---|
| `tools/base.py` | The passport standard | *What is a tool?* | Every tool has a different shape, and the loop needs special cases |
| `tools/builtin/*.py` | The passengers | *What can it do?* | Nothing to run |
| `tools/builtin/__init__.py` | The passenger list | *Which ones ship with the app?* | The registry would have to know every file |
| `tools/registry.py` | Check-in and security | *Find it, check it, run it* | Validation, hooks and approval copied into 12 tools |
| `tools/discovery.py` | Visa on arrival | *Are there tools from outside?* | Users would have to edit this repo to add one |
| `tools/mcp/mcp_tool.py` | An interpreter | *Is it from another program?* | Remote tools would need their own loop |
| `tools/subagents.py` | A travel agency | *Is it really another agent?* | Delegation would need special handling |

**The design in one line:** `base.py` defines the shape, so `registry.py` can treat all tools alike,
so `agent.py` never needs to know what any tool does.

---

## Part 3: `base.py`, the contract

### The `Tool` class ([`tools/base.py:121-210`](../tools/base.py#L121-L210))

| Member | Who provides it | Who uses it |
|---|---|---|
| `name` | each tool | model, registry, UI, hooks |
| `description` | each tool | model, and the system prompt |
| `kind` | each tool | safety (is it risky?) and UI (which colour?) |
| `schema` | each tool | validation, and the model |
| `execute(invocation)` | each tool, **compulsory** | registry |
| `validate_params(params)` | inherited | registry |
| `effects(params, cwd)` | **every tool should**. Without it each call needs a question | registry, then safety |
| `get_confirmation(invocation)` | inherited, may be overridden | registry, then safety |
| `to_openai_schema()` | inherited | agent loop, through the registry |

A new tool provides five things and inherits four. That is why tools are so short.

### The data that travels

| Class | Direction | Holds |
|---|---|---|
| `ToolInvocation` ([`tools/base.py:101`](../tools/base.py#L101)) | into the tool | `params` and `cwd` |
| `ToolResult` ([`tools/base.py:61`](../tools/base.py#L61)) | out of the tool | `success`, `output`, `error`, `metadata`, `truncated`, `diff`, `exit_code` |
| `ToolConfirmation` ([`tools/base.py:110`](../tools/base.py#L110)) | tool to human | what is about to happen, with a diff or command |
| `FileDiff` ([`tools/base.py:28`](../tools/base.py#L28)) | inside the other two | old and new text; `to_diff()` makes a unified diff |

**A result has two audiences.** Understand this and you understand the design:

```
ToolResult ─┬─ to_model_output() ──▶ the MODEL   output, or "Error: … Output: …"
            └─ metadata, diff, exit_code, truncated ──▶ the HUMAN, through the UI
```
The model gets text worth its tokens. The person gets a coloured diff. `to_model_output` is
[`tools/base.py:89-97`](../tools/base.py#L89-L97).

### One schema, two jobs
A tool writes this once ([`tools/builtin/shell.py:51-56`](../tools/builtin/shell.py#L51-L56)):
```python
class ShellParams(BaseModel):
    command: str = Field(..., description="The shell command to execute")
    timeout: int = Field(120, ge=1, le=600, description="Timeout in seconds (default: 120)")
```
**Job 1: tell the model.** `to_openai_schema` ([`tools/base.py:176`](../tools/base.py#L176)) turns it into JSON:
```json
{"name": "shell", "description": "Execute a shell command. ...",
 "parameters": {"type": "object",
   "properties": {"command": {"type": "string", "description": "The shell command to execute"},
                  "timeout": {"type": "integer", "default": 120, "minimum": 1, "maximum": 600}},
   "required": ["command"]}}
```
**Job 2: check the model.** `validate_params` ([`tools/base.py:138`](../tools/base.py#L138)) builds `schema(**params)` and turns
each problem into a sentence: `Parameter 'command': Field required`.

Because both come from one class, what you promise and what you check **can never disagree**.

If a params class contains another Pydantic model, its description travels along in `$defs`. Still, keep
parameters flat where you can: models fill in simple shapes more reliably.

`schema` may also be a plain dictionary ([`tools/base.py:197-208`](../tools/base.py#L197-L208)). That path is for MCP tools, which
arrive with JSON schemas already made. Dictionary schemas are not validated here: `validate_params`
returns no errors for them, and the remote server does the checking.

### Is this tool risky?
The tool says it in `effects`: which files it reads or writes, which command it runs. The arguments decide, so
`write_file` answers differently for a new file and for one that exists. A tool that says nothing counts as `UNKNOWN`,
and that needs a question. More in [13](13-safety-and-approval.md).

---

## Part 4: `registry.py`, the gatekeeper

### Two dictionaries
`_tools` and `_mcp_tools` ([`tools/registry.py:17-18`](../tools/registry.py#L17-L18)). `get` looks in `_tools` first, so a local tool
beats an MCP tool with the same name.

Registering a name twice replaces the first and logs a warning ([`tools/registry.py:22`](../tools/registry.py#L22)). That is a
feature: a custom tool named `grep` overrides the built-in one.

### What the model is allowed to see
`get_tools` ([`tools/registry.py:47-56`](../tools/registry.py#L47-L56)) joins both dictionaries and applies `allowed_tools`, if set.
`get_schemas` converts them. This is how a subagent gets only six tools.

**Hiding is not forbidding.** A model can still ask for a tool it was not shown. So `invoke` checks the same
rule again ([`tools/registry.py:74`](../tools/registry.py#L74)). It did not always: once, a "read-only" subagent could write files (B7).

### `invoke`: the only door ([`tools/registry.py:64-154`](../tools/registry.py#L64-L154))

```
name, params
   │
   ▼
1  find it            unknown, or not allowed? ▶ "Unknown tool: x"
2  validate           bad args? ────────────▶ "Invalid parameters: …"
3  before_tool hooks  exit code 2? ─────────▶ "Blocked by the hook …"
4  effects            the tool says what it will do
5  authorize          deny? ────────────────▶ "Operation rejected by safety policy: …"
                      ask the human: no? ───▶ "User rejected the operation"
6  execute            exception? ───────────▶ "Internal error: …"
7  after_tool hooks
   │
   ▼
ToolResult            always. This method never raises for a tool's fault.
```

Every failure becomes a `ToolResult` the model can read. One place for validation, hooks, approval and
error handling means a new tool gets all four for free. Steps 1 to 5 are `prepare`, the rest is `run`.

**Side by side:** neighbouring calls that only read (`effects(...).only_reads`) run at the same time. Everything else waits
for its turn. Hooks and questions never overlap, and results keep the order of the calls.

### Building the default set
`create_default_registry` ([`tools/registry.py:157`](../tools/registry.py#L157)): one instance of each built-in class, then one
`SubagentTool` per definition.

---

## Part 5: `discovery.py`, tools from outside

`discover_all` ([`tools/discovery.py:72`](../tools/discovery.py#L72)) looks in two places:
1. `<working directory>/.ai-agent/tools/*.py`
2. `<OS config folder>/.ai-agent/tools/*.py`, for tools you want in every project

For each file that does not start with `__`: import it, find `Tool` subclasses **defined in that
file**, create them, register them.

| Good | Not so good |
|---|---|
| A user adds a tool without touching your code | It runs any Python in that folder at start-up. Opening an untrusted project means running its code |
| One broken file does not stop the others. You get a warning naming the file and the error ([`tools/discovery.py:68`](../tools/discovery.py#L68)) | Tools load only at start-up |

**Discovery or MCP?** Discovery is Python, in this process, quick to write. MCP is any language, in its
own process, usable by other agents too.

---

## Part 6: The life of one tool call

Follow `grep(pattern="TODO")` from birth to result.

| # | What | Where |
|---|---|---|
| **At start-up** | | |
| 1 | `GrepTool` is listed | [`tools/builtin/__init__.py:37`](../tools/builtin/__init__.py#L37) |
| 2 | An instance is registered under `"grep"` | [`tools/registry.py:163`](../tools/registry.py#L163) |
| 3 | Its name and first 100 characters of description go into the system prompt | [`prompts/system.py:238-242`](../prompts/system.py#L238-L242) |
| **Each turn** | | |
| 4 | Its full schema is produced | [`agent/agent.py:56`](../agent/agent.py#L56), [`tools/base.py:176`](../tools/base.py#L176) |
| 5 | The client wraps it as a `function` | [`client/llm_client.py:86`](../client/llm_client.py#L86) |
| 6 | It is sent with the conversation | [`client/llm_client.py:129`](../client/llm_client.py#L129) |
| **The model decides** | | |
| 7 | Its reply contains name and argument text | (remote) |
| 8 | The text becomes a dictionary | [`client/response.py:85`](../client/response.py#L85) |
| 9 | A `ToolCall` reaches the loop | [`agent/agent.py:72`](../agent/agent.py#L72) |
| **It runs** | | |
| 10 | The UI shows "running" | [`main.py:189`](../main.py#L189) |
| 11 | The registry checks and executes | [`agent/agent.py:140`](../agent/agent.py#L140) |
| 12 | `GrepParams(**invocation.params)` gives typed values | [`tools/builtin/grep.py:68`](../tools/builtin/grep.py#L68) |
| 13 | `ToolResult.success_result(text, metadata=…)` | [`tools/builtin/grep.py:107`](../tools/builtin/grep.py#L107) |
| **It comes back** | | |
| 14 | Human: panel with match count | [`main.py:198`](../main.py#L198), [`ui/tui.py:385`](../ui/tui.py#L385) |
| 15 | Model: `to_model_output()` becomes a `tool` message | [`agent/agent.py:157`](../agent/agent.py#L157), [`agent/agent.py:163`](../agent/agent.py#L163) |
| 16 | The next model call includes it | [`agent/agent.py:62`](../agent/agent.py#L62) |

Notice that the model meets a tool in **two** places: briefly in the system prompt (3), and in full
through the `tools` field (4 to 6). The full one is what it uses to fill in arguments.

---

## Part 7: The 14 built-in tools

Each file has the same shape: a `Params` class, then a `Tool` class with five members.

### `read_file` (`tools/builtin/read_file.py`)
**Params:** `path`, `offset` (first line, from 1), `limit`, `symbol` (read just one function or class).
**How:** checks it exists, is a file, is under 10 MB and is not binary. Reads UTF-8, falling back to
Latin-1. Takes the slice, adds line numbers, stops at 12,000 tokens and says where to go on.
**Why line numbers?** The model can cite them, and ask for `offset=200` next.
**Large code files** (over 5,000 tokens) return their outline first, unless a part was asked for.
**Nice touch:** `Showing lines 1-50 of 900` tells the model there is more.
Asking for lines past the end gives an error that says how long the file is.

### The workspace: one door to files and commands
[`workspace/`](../workspace/workspace.py) belongs to the session. `read_file`, `edit`, `write_file`, `shell` and the hooks all go through it.

| It… | So that… |
|---|---|
| remembers what the model has seen of each file, with a fingerprint of the content | nothing is changed blindly. A file that was never read, or that you or a command changed since, must be read (again) first |
| compares all files before and after a command | the model learns what a command changed, not only what it printed. About 0.15 seconds for 5,000 files. Files that git ignores are not watched |
| parses a file after a change ([`workspace/syntax.py`](../workspace/syntax.py)) | a *new* syntax error is reported at once. A template that never parsed is not |
| adds the `AGENTS.md` of a subfolder when a file there is first touched | its rules are known in time. After a summary they are shown again |

### `write_file` (`tools/builtin/write_file.py`)
**Params:** `path`, `content`, `create_directories` (default true).
**Safety:** overwriting asks you, and needs that the model has read **all** of the file. Creating a new file does neither.

### `edit` (`tools/builtin/edit_file.py`)
**Params:** `path`, `old_string`, `new_string`, `replace_all`.
**How:** replaces text. [`workspace/match.py`](../workspace/match.py) looks for it in this order: exactly, without line numbers copied from
`read_file`, then with different trailing spaces or *one* different indentation for all lines.

| Situation | Response |
|---|---|
| Text not found | The most similar place, with its real lines to copy from |
| Found more than once, in whatever way | Error asking for more context, or `replace_all`. **It never guesses** |
| Empty `old_string` on an existing file | Error pointing to `write_file` |
| Done | The changed place as it is now, so nobody has to read it again |

**Why not line numbers?** They go stale after the first edit. Text is self-checking.
**What you approve is what happens:** the question and the edit use the same `_prepare`. An edit that cannot work does not ask.
**Line endings, encoding and byte order mark** stay as they were. Otherwise git would show every line as changed.

**Who uses this?** When a signature changes or a name disappears, the result lists the likely callers
([`tools/search/usages.py`](../tools/search/usages.py)). `write_file` does the same. See [18](18-code-search.md), Part 6.

### `shell` (`tools/builtin/shell.py`)
**Params:** `command`, `timeout` (1 to 600, default 120), `cwd`.
**How:** checks a blocked list, removes secrets from the environment, runs the command, returns output, errors, exit code
and the files it changed.
**Which shell:** `bash`. On Windows the one of Git for Windows, and `cmd.exe` only if that is missing. `get_shell` in
[`workspace/command.py`](../workspace/command.py) both starts it and tells the model its name and rules, so the two cannot differ.
**Pipes:** `pytest | tail` fails if the tests fail (`pipefail`). Not with `| head`: it stops reading, which would look like a failure.
**Secrets:** any variable matching `*KEY*`, `*TOKEN*` or `*SECRET*` is dropped. Verified: an exported `API_KEY` is not
visible to commands. A key in `config.toml` is never in the environment at all.
**Cap:** 30,000 characters. The middle is cut, because the error or test result usually comes last. All of it goes into a file.
**Timeout and Ctrl+C** stop the whole process tree. Stopping only the shell would leave the real command running. After a
timeout the model still gets what was printed until then.
**Something left running,** such as a server started in the background, does not block: the result comes after a second and says so.
**Trying something out:** each session has a scratch folder in the temporary folder of the system. The model may write there without a
question, it is not a part of the project, and it is deleted at the end.
**Input:** commands get none. One that waits for an answer ends instead of hanging.

### `list_dir` (`tools/builtin/list_dir.py`)
**Params:** `path`, `include_hidden`. Folders first with a trailing `/`, then files. No size limit.

### `grep` (`tools/builtin/grep.py`)
**Params:** `pattern` (a regular expression), `path`, `glob`, `case_insensitive`, `output_mode`, `context`, `offset`.
**How:** searches every file that belongs to the project, as git sees it ([`utils/files.py`](../utils/files.py)).
Then it ranks the files: rare words, paths and definitions count more, tests and documentation less
([`tools/search/ranking.py`](../tools/search/ranking.py)). Matches are shown with the function around them.
**Limits:** few matches are shown completely. Otherwise only the files that are almost as good as the best one,
and all others by name or number ([`tools/search/report.py`](../tools/search/report.py)). Complete lists come in
pages: `output_mode="files_with_matches"` or `"content"`.
**Safety:** of files such as `.env`, only the number of matches is shown.

### `glob` (`tools/builtin/glob.py`)
**Params:** `pattern`, `path`. Files only, code first, at most 100 names, the rest counted by folder. Files that git
ignores are left out, unless the pattern starts with their folder.

### `code_outline` (`tools/builtin/code_outline.py`)
**Params:** `path`. For a file: its classes and functions with line numbers. For a folder: its files with their main names,
shortened to about 1,000 tokens, plus the files that others use most.
It disappears with `[code_index] enabled = false`.

### `web_search` (`tools/builtin/web_search.py`)
**Params:** `query`, `max_results`. Uses DuckDuckGo, limited to the past year. Returns titles, links and
snippets. The search library is synchronous, so it runs in a thread.

### `web_fetch` (`tools/builtin/web_fetch.py`)
**Params:** `url`, `timeout`. Follows redirects, accepts only `http` and `https`, caps at 100 KB. Returns
raw HTML, which wastes tokens: converting to plain text first would help. It can also reach addresses
inside your network, which matters if this ever runs on a server.

### `todos` (`tools/builtin/todo.py`)
**Params:** `items`: the whole list, each with `content` and `status` (`pending`, `in_progress`, `completed`). It replaces
the list before, so nobody needs ids. Open items are part of every summary, and are shown once more before the end.
**Why does a to-do list help a model?** It moves the plan out of the model's head and into text that is
repeated back, which keeps long tasks on track.

### `memory` (`tools/builtin/memory.py`)
**Params:** `action` (`set`, `get`, `delete`, `list`, `clear`), `key`, `value`. Saved to disk. See
[08](08-memory.md).

### `background` (`tools/builtin/background.py`)
**Params:** `id`, `wait_for`, `timeout`, `stop`. A server never ends, so waiting for its end is wrong. `shell` with `background: true`
starts it and comes back after its first output:
```
shell(background) ──▶ "bg1 still runs: ready on 8000"
   agent works: edits, curl http://localhost:8000 …
background(bg1, wait_for="POST /") ──▶ only what is new
   bg1 crashes ──▶ the harness tells the model before its next reply
session ends, /clear, /resume, /stop ──▶ it and everything it started are stopped
```

| Trap | What we do |
|---|---|
| The server prints without end | Start and end of the output are kept, the middle is dropped |
| It crashes and nobody looks | `take_ended` in `workspace/background.py`, asked before every request to the model |
| It changes files while the agent edits others | `_known` in `workspace/workspace.py` holds the last known state. Changes of a tool are entered there, so they are not blamed on it |
| You edit a file between two requests | That may be you or the command. Nobody can know, so `/undo` leaves it alone |
| Tests run in the background, and the code changes meanwhile | Their result does not count as a check of the new code |
| The model writes `server &`, as it learned it | What a command leaves running becomes `bg1` by itself, so it can be stopped and ends with the session. Seen with a real model: before, a server went on and nobody knew |
| It is stopped while it still starts other programs | On Windows a job object ([`workspace/windows_job.py`](../workspace/windows_job.py)), elsewhere the process group. Listing the children and then stopping them is too slow |
| Ctrl+C on Windows reaches every program of the console | It gets a process group of its own |

### `ask_user` (`tools/builtin/ask_user.py`)
**Params:** `question`, `options` (up to four). You pick a letter, write something else, or press Enter to let the agent decide.
```
request can mean two things ──▶ ask_user ──▶ can somebody answer?
                                              ├─ yes, "b"   ──▶ "The user answered: SQLite"
                                              ├─ yes, Enter ──▶ "no answer": decide, say what you assumed
                                              └─ no (script, subagent) ──▶ "Nobody can answer": the same
```
The question is the easy part. What follows from it is not:

| Case | What happens | Where |
|---|---|---|
| One reply holds the question and an edit | The edit was written without the answer. It is not run, and the model is told why | `_run_tools` in `agent/run.py` |
| The conversation gets long | Old tool results are cleared, but this one is something you said. It stays, and every summary names it | `from_user` in `context/conversation.py`, `context/summary.py` |
| You refused something, then your answer allows it | The refusal is forgotten and you are asked for the permission again. The answer itself is no permission | `ask_user` in `safety/approval.py` |
| You press Ctrl+C at the question | The request stops | `_ask_question` in `main.py` |

### Facts at a glance (measured)

| Tool | Says in `effects` | Asks you, by default |
|---|---|---|
| `read_file`, `list_dir`, `grep`, `glob`, `code_outline` | reads | outside the project, or secrets |
| `edit` | writes | outside the project, or protected files |
| `write_file` | writes, perhaps replaces | also if the file exists |
| `shell` | a command | unless it is known to be harmless |
| `web_search`, `web_fetch` | network | never |
| `memory`, `todos`, `ask_user`, `background`, subagents | nothing outside | never. The tools of a subagent ask for themselves |
| MCP and custom tools | what they say, else unknown | if unknown |

---

## Part 8: Make your own

### Way 1: a drop-in tool, with no change to the repo
Create `.ai-agent/tools/word_count.py`, restart, and check `/tools`.
```python
from pydantic import BaseModel, Field
from tools.base import Tool, ToolInvocation, ToolKind, ToolResult

class WordCountParams(BaseModel):
    text: str = Field(..., description="Text to count")

class WordCountTool(Tool):
    name = "word_count"
    description = "Count the words in a piece of text."
    kind = ToolKind.READ
    schema = WordCountParams

    async def execute(self, invocation: ToolInvocation) -> ToolResult:
        params = WordCountParams(**invocation.params)
        return ToolResult.success_result(f"{len(params.text.split())} words")
```
If it does not appear, look for a *Skipping custom tool* warning at start-up.

### Way 2: a built-in tool (tested)
**Two files.**

1. Create `tools/builtin/file_info.py`:
```python
from datetime import datetime

from pydantic import BaseModel, Field

from tools.base import Tool, ToolInvocation, ToolKind, ToolResult
from utils.paths import resolve_path


class FileInfoParams(BaseModel):
    path: str = Field(..., description="File to inspect (relative to working directory or absolute)")


class FileInfoTool(Tool):
    name = "file_info"
    description = "Get a file's size, line count and last-modified time without reading its content."
    kind = ToolKind.READ
    schema = FileInfoParams

    async def execute(self, invocation: ToolInvocation) -> ToolResult:
        params = FileInfoParams(**invocation.params)
        path = resolve_path(invocation.cwd, params.path)

        if not path.is_file():
            return ToolResult.error_result(f"Not a file: {path}. Use list_dir to see what exists.")

        stat = path.stat()
        with open(path, "rb") as f:
            lines = sum(1 for _ in f)
        modified = datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds")

        return ToolResult.success_result(
            f"{path.name}: {stat.st_size} bytes, {lines} lines, modified {modified}",
            metadata={"path": str(path), "bytes": stat.st_size, "lines": lines},
        )
```
2. In `tools/builtin/__init__.py`: import it, and add `FileInfoTool` to the list returned at
   [`tools/builtin/__init__.py:30-44`](../tools/builtin/__init__.py#L30-L44).

Done. Schema, validation, hooks, approval and a screen panel all work. Tested output:
`a.txt: 17 bytes, 3 lines, modified 2026-12-15T17:27:45`.

### The checklist to recite while coding live
1. **Params** class, every field described.
2. **Tool** class: `name`, `description`, `kind`, `schema`, `execute`.
3. Parse: `Params(**invocation.params)`.
4. Paths always through `resolve_path(invocation.cwd, …)`.
5. Expected problems: `return ToolResult.error_result(...)` with a hint. Do not raise.
6. Limit the output, and say so when you cut it.
7. Say in `effects` what it does. **Safety only knows what you say there**, and without it every call asks. Override
   `get_confirmation` if the user should see a diff or a command. `kind` is only a colour.
8. Never block: `await`, or `asyncio.to_thread`.
9. Register it in `__init__.py`, in **both** places.

### Other changes

| I want to… | Where |
|---|---|
| Remove a tool for everyone | Delete it from the list in `tools/builtin/__init__.py` |
| Limit tools for one project | `allowed_tools = ["read_file", "grep"]` in `config.toml`, above any `[section]` |
| Give a tool its own screen panel | A new `elif name == …` in [`ui/tui.py:244`](../ui/tui.py#L244) |
| Give a tool access to settings | Already there: `self.config` |
| Let a tool remember things during a session | Keep state on `self`, as `TodosTool` does at [`tools/builtin/todo.py:21`](../tools/builtin/todo.py#L21) |

---

## Part 9: Interview questions

**Walk me through adding a tool.** Use the checklist above, and create it while you talk.

**How does the model know which tool to use?** From the name, description and schema in the `tools`
field. No code matches words to tools.

**Why return errors instead of raising?** The model is the only one who can fix its call. It needs to
read the problem.

**Why both `kind` and `effects`?** `kind` is a colour on the screen. `effects` is what this particular call will do, and
the only thing that permission depends on.

**Where would you add caching?** In `invoke`, for calls that only read, keyed by name and
arguments, and cleared after any mutating call.

**What happens if the model invents a tool?** The registry answers "Unknown tool", and the model tries
something else. This happened for a real reason once: the system prompt recommended a tool named
`apply_patch` that was never registered. Prompts and code drift apart, so a test now checks it.

**How would you handle 200 tools?** Their schemas would fill the context and confuse the model. Show
only relevant ones per task, or offer one `search_tools` tool that reveals others on request.

## Recall check
1. What five members must a tool provide?
2. What are the seven steps of `invoke`?
3. Who reads `metadata`, and who reads `output`?
4. In which two places is `allowed_tools` applied, and why both?
5. Which two places must you edit in `__init__.py`?

<details><summary>Answers</summary>

1. `name`, `description`, `kind`, `schema`, `execute`.
2. Find, validate, before hook, effects, permission, execute, after hook.
3. The UI reads `metadata`. The model reads `output`.
4. In `get_tools`, so the model does not see the others, and in `invoke`, because it could ask anyway.
5. The import, and the list in `get_all_builtin_tools`. (`__all__` too, for tidiness.)
</details>

**Sources:** [Anthropic, Writing effective tools for agents](https://anthropic.com/engineering/writing-tools-for-agents)
