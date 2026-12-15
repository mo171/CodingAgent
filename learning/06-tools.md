# 06 · Tools

This is the course to know best. Tools are what turn a model into an agent, and this repo's tool
system is its strongest piece of design.

**You will learn:** what a tool is to a model, why `base.py`, `registry.py` and `discovery.py` each
exist, how one tool call travels through every layer, what all 11 tools do, and how to add your own.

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
5. **No overlap.** More tools is not better. Every schema costs tokens on every call. The 13 schemas
   here measure about 1,900 tokens.

---

## Part 2: Why each file exists

Imagine an airport.

| File | Airport role | The question it answers | Without it |
|---|---|---|---|
| `tools/base.py` | The passport standard | *What is a tool?* | Every tool has a different shape, and the loop needs special cases |
| `tools/builtin/*.py` | The passengers | *What can it do?* | Nothing to run |
| `tools/builtin/__init__.py` | The passenger list | *Which ones ship with the app?* | The registry would have to know every file |
| `tools/registry.py` | Check-in and security | *Find it, check it, run it* | Validation, hooks and approval copied into 11 tools |
| `tools/discovery.py` | Visa on arrival | *Are there tools from outside?* | Users would have to edit this repo to add one |
| `tools/mcp/mcp_tool.py` | An interpreter | *Is it from another program?* | Remote tools would need their own loop |
| `tools/subagents.py` | A travel agency | *Is it really another agent?* | Delegation would need special handling |

**The design in one line:** `base.py` defines the shape, so `registry.py` can treat all tools alike,
so `agent.py` never needs to know what any tool does.

---

## Part 3: `base.py`, the contract

### The `Tool` class ([`tools/base.py:109-193`](../tools/base.py#L109-L193))

| Member | Who provides it | Who uses it |
|---|---|---|
| `name` | each tool | model, registry, UI, hooks |
| `description` | each tool | model, and the system prompt |
| `kind` | each tool | safety (is it risky?) and UI (which colour?) |
| `schema` | each tool | validation, and the model |
| `execute(invocation)` | each tool, **compulsory** | registry |
| `validate_params(params)` | inherited | registry |
| `is_mutating(params)` | inherited, may be overridden | registry |
| `get_confirmation(invocation)` | inherited, may be overridden | registry, then safety |
| `to_openai_schema()` | inherited | agent loop, through the registry |

A new tool provides five things and inherits four. That is why tools are so short.

### The data that travels

| Class | Direction | Holds |
|---|---|---|
| `ToolInvocation` ([`tools/base.py:92`](../tools/base.py#L92)) | into the tool | `params` and `cwd` |
| `ToolResult` ([`tools/base.py:56`](../tools/base.py#L56)) | out of the tool | `success`, `output`, `error`, `metadata`, `truncated`, `diff`, `exit_code` |
| `ToolConfirmation` ([`tools/base.py:98`](../tools/base.py#L98)) | tool to human | what is about to happen, with a diff or command |
| `FileDiff` ([`tools/base.py:23`](../tools/base.py#L23)) | inside the other two | old and new text; `to_diff()` makes a unified diff |

**A result has two audiences.** Understand this and you understand the design:

```
ToolResult ─┬─ to_model_output() ──▶ the MODEL   output, or "Error: … Output: …"
            └─ metadata, diff, exit_code, truncated ──▶ the HUMAN, through the UI
```
The model gets text worth its tokens. The person gets a coloured diff. `to_model_output` is
[`tools/base.py:84-88`](../tools/base.py#L84-L88).

### One schema, two jobs
A tool writes this once ([`tools/builtin/shell.py:31-36`](../tools/builtin/shell.py#L31-L36)):
```python
class ShellParams(BaseModel):
    command: str = Field(..., description="The shell command to execute")
    timeout: int = Field(120, ge=1, le=600, description="Timeout in seconds (default: 120)")
```
**Job 1: tell the model.** `to_openai_schema` ([`tools/base.py:163`](../tools/base.py#L163)) turns it into JSON:
```json
{"name": "shell", "description": "Execute a shell command. ...",
 "parameters": {"type": "object",
   "properties": {"command": {"type": "string", "description": "The shell command to execute"},
                  "timeout": {"type": "integer", "default": 120, "minimum": 1, "maximum": 600}},
   "required": ["command"]}}
```
**Job 2: check the model.** `validate_params` ([`tools/base.py:125`](../tools/base.py#L125)) builds `schema(**params)` and turns
each problem into a sentence: `Parameter 'command': Field required`.

Because both come from one class, what you promise and what you check **can never disagree**.

**One limit:** only `properties` and `required` are copied. If a params class contains *another* Pydantic model,
the schema refers to a `$defs` block that was left behind. Verified. Keep parameters flat.

`schema` may also be a plain dictionary ([`tools/base.py:180-191`](../tools/base.py#L180-L191)). That path is for MCP tools, which
arrive with JSON schemas already made. Dictionary schemas are not validated here: `validate_params`
returns no errors for them, and the remote server does the checking.

### Is this tool risky?
`is_mutating` ([`tools/base.py:143`](../tools/base.py#L143)) says yes for write, shell, network and memory. It receives `params`
so that a tool could answer differently per call, though none does yet. Subagents and MCP tools
override it to always say yes, because nobody can be sure what they will do.

---

## Part 4: `registry.py`, the gatekeeper

### Two dictionaries
`_tools` and `_mcp_tools` ([`tools/registry.py:16-17`](../tools/registry.py#L16-L17)). `get` looks in `_tools` first, so a local tool
beats an MCP tool with the same name.

Registering a name twice replaces the first and logs a warning ([`tools/registry.py:25`](../tools/registry.py#L25)). That is a
feature: a custom tool named `grep` overrides the built-in one.

### What the model is allowed to see
`get_tools` ([`tools/registry.py:50-63`](../tools/registry.py#L50-L63)) joins both dictionaries and applies `allowed_tools`, if set.
`get_schemas` converts them. This is how a subagent gets only four tools.

**Careful:** this filter only **hides**. `invoke` uses `get`, which ignores it. Verified: with
`allowed_tools=["read_file"]`, calling `write_file` still wrote the file (B7). Hiding is not forbidding.

### `invoke`: the only door ([`tools/registry.py:68-144`](../tools/registry.py#L68-L144))

```
name, params
   │
   ▼
1  find it            unknown? ─────────────▶ "Unknown tool: x"
2  validate           bad args? ────────────▶ "Invalid parameters: …"
3  before_tool hooks
4  get_confirmation   tool describes what it will do (or None, if read-only)
5  check_approval     rejected? ────────────▶ "Operation rejected by safety policy"
                      ask the human: no? ───▶ "User rejected the operation"
6  execute            exception? ───────────▶ "Internal error: …"
7  after_tool hooks
   │
   ▼
ToolResult            always. This method never raises for a tool's fault.
```

Every failure becomes a `ToolResult` the model can read. One place for validation, hooks, approval and
error handling means a new tool gets all four for free.

### Building the default set
`create_default_registry` ([`tools/registry.py:147`](../tools/registry.py#L147)): one instance of each built-in class, then one
`SubagentTool` per definition.

---

## Part 5: `discovery.py`, tools from outside

`discover_all` ([`tools/discovery.py:68`](../tools/discovery.py#L68)) looks in two places:
1. `<working directory>/.ai-agent/tools/*.py`
2. `<OS config folder>/.ai-agent/tools/*.py`, for tools you want in every project

For each file that does not start with `__`: import it, find `Tool` subclasses **defined in that
file**, create them, register them.

| Good | Not so good |
|---|---|
| A user adds a tool without touching your code | Every error is swallowed ([`tools/discovery.py:65`](../tools/discovery.py#L65)). A typo makes your tool silently missing. Verified |
| One broken file does not stop the others | It runs any Python in that folder at start-up. Opening an untrusted project means running its code |

**Discovery or MCP?** Discovery is Python, in this process, quick to write. MCP is any language, in its
own process, usable by other agents too.

---

## Part 6: The life of one tool call

Follow `grep(pattern="TODO")` from birth to result.

| # | What | Where |
|---|---|---|
| **At start-up** | | |
| 1 | `GrepTool` is listed | [`tools/builtin/__init__.py:35`](../tools/builtin/__init__.py#L35) |
| 2 | An instance is registered under `"grep"` | [`tools/registry.py:151`](../tools/registry.py#L151) |
| 3 | Its name and first 100 characters of description go into the system prompt | [`prompts/system.py:238-242`](../prompts/system.py#L238-L242) |
| **Each turn** | | |
| 4 | Its full schema is produced | [`agent/agent.py:55`](../agent/agent.py#L55), [`tools/base.py:163`](../tools/base.py#L163) |
| 5 | The client wraps it as a `function` | [`client/llm_client.py:36`](../client/llm_client.py#L36) |
| 6 | It is sent with the conversation | [`client/llm_client.py:70`](../client/llm_client.py#L70) |
| **The model decides** | | |
| 7 | Its reply contains name and argument text | (remote) |
| 8 | The text becomes a dictionary | [`client/response.py:81`](../client/response.py#L81) |
| 9 | A `ToolCall` reaches the loop | [`agent/agent.py:71`](../agent/agent.py#L71) |
| **It runs** | | |
| 10 | The UI shows "running" | [`main.py:98`](../main.py#L98) |
| 11 | The registry checks and executes | [`agent/agent.py:127`](../agent/agent.py#L127) |
| 12 | `GrepParams(**invocation.params)` gives typed values | [`tools/builtin/grep.py:28`](../tools/builtin/grep.py#L28) |
| 13 | `ToolResult.success_result(text, metadata=…)` | [`tools/builtin/grep.py:88`](../tools/builtin/grep.py#L88) |
| **It comes back** | | |
| 14 | Human: panel with match count | [`main.py:107`](../main.py#L107), [`ui/tui.py:384`](../ui/tui.py#L384) |
| 15 | Model: `to_model_output()` becomes a `tool` message | [`agent/agent.py:144`](../agent/agent.py#L144), [`agent/agent.py:150`](../agent/agent.py#L150) |
| 16 | The next model call includes it | [`agent/agent.py:61`](../agent/agent.py#L61) |

Notice that the model meets a tool in **two** places: briefly in the system prompt (3), and in full
through the `tools` field (4 to 6). The full one is what it uses to fill in arguments.

---

## Part 7: The 11 built-in tools

Each file has the same shape: a `Params` class, then a `Tool` class with five members.

### `read_file` (`tools/builtin/read_file.py`)
**Params:** `path`, `offset` (first line, from 1), `limit`.
**How:** checks it exists, is a file, is under 10 MB and is not binary. Reads UTF-8, falling back to
Latin-1. Takes the slice, adds line numbers, caps at 25,000 tokens.
**Why line numbers?** The model can cite them, and ask for `offset=200` next.
**Nice touch:** `Showing lines 1-50 of 900` tells the model there is more.
**Broken today:** files over 25,000 tokens fail completely, because `truncate_text` is called with the
wrong arguments (B11).

### `write_file` (`tools/builtin/write_file.py`)
**Params:** `path`, `content`, `create_directories` (default true).
**How:** remembers the old text, writes the new, returns a diff.
**Safety:** overwriting sets `is_dangerous=True` ([`tools/builtin/write_file.py:66`](../tools/builtin/write_file.py#L66)), so you are asked.
Creating a new file does not.

### `edit` (`tools/builtin/edit_file.py`)
**Params:** `path`, `old_string`, `new_string`, `replace_all`.
**How:** exact text replacement, with three rules that protect against model mistakes:

| Situation | Response |
|---|---|
| Text not found | Error listing up to three **similar lines** with numbers ([`tools/builtin/edit_file.py:181`](../tools/builtin/edit_file.py#L181)) |
| Found more than once | Error asking for more context, or `replace_all` |
| Empty `old_string` on an existing file | Error pointing to `write_file` |

**Why not line numbers?** They go stale after the first edit. Text is self-checking: if the file changed,
the edit fails instead of damaging the wrong line. Also note that the error messages are the best in
the repo. Copy their style.
**On Windows** it converts a file with `\n` endings to `\r\n` (B27).

### `shell` (`tools/builtin/shell.py`)
**Params:** `command`, `timeout` (1 to 600, default 120), `cwd`.
**How:** checks a blocked list, removes secrets from the environment, runs through `cmd.exe` or `bash`,
enforces the timeout, returns output, errors and exit code.
**Secrets:** any variable matching `*KEY*`, `*TOKEN*` or `*SECRET*` is dropped
([`tools/builtin/shell.py:143-160`](../tools/builtin/shell.py#L143-L160)). Verified: `API_KEY` is not visible to commands.
**Cap:** 100 KB.
**On Windows** commands containing double quotes break (B21). `echo "a b"` printed `\"a b\"`.

### `list_dir` (`tools/builtin/list_dir.py`)
**Params:** `path`, `include_hidden`. Folders first with a trailing `/`, then files. No size limit.

### `grep` (`tools/builtin/grep.py`)
**Params:** `pattern` (a regular expression), `path`, `case_insensitive`.
**How:** walks up to 500 text files, skipping `node_modules`, `.git`, `__pycache__` and virtual
environments. Groups matches under `=== file ===` headings with line numbers.
**Weak spots:** no limit on output. Measured: one broad search returned about 79,000 tokens. Also
fails when a match is outside the working directory (B18).

### `glob` (`tools/builtin/glob.py`)
**Params:** `pattern`, `path`. Uses `Path.glob`, files only, at most 1,000 results.
**Weak spot:** unlike `grep`, it does **not** skip `node_modules` or `.venv`. Its `_find_files` method,
which would, is never called.

### `web_search` (`tools/builtin/web_search.py`)
**Params:** `query`, `max_results`. Uses DuckDuckGo, limited to the past year. Returns titles, links and
snippets. `max_results` is accepted but ignored, and the call blocks the event loop (B24).

### `web_fetch` (`tools/builtin/web_fetch.py`)
**Params:** `url`, `timeout`. Follows redirects, accepts only `http` and `https`, caps at 100 KB. Returns
raw HTML, which wastes tokens: converting to plain text first would help. It can also reach addresses
inside your network, which matters if this ever runs on a server.

### `todos` (`tools/builtin/todo.py`)
**Params:** `action` (`add`, `complete`, `list`, `clear`), `id`, `content`. Kept in a dictionary on the
tool object, so it lasts as long as the session.
**Why does a to-do list help a model?** It moves the plan out of the model's head and into text that is
repeated back, which keeps long tasks on track.

### `memory` (`tools/builtin/memory.py`)
**Params:** `action` (`set`, `get`, `delete`, `list`, `clear`), `key`, `value`. Saved to disk. See
[08](08-memory.md).

### Facts at a glance (measured)

| Tool | Kind | Mutating | Asks you, by default |
|---|---|---|---|
| `read_file`, `list_dir`, `grep`, `glob` | read | no | never |
| `write_file` | write | yes | when overwriting, or outside the folder |
| `edit` | write | yes | only outside the folder |
| `shell` | shell | yes | should for unknown commands; today it does not (B4) |
| `web_search`, `web_fetch` | network | yes | never |
| `todos`, `memory` | memory | yes | never |
| subagents | read | yes | never |
| MCP tools | mcp | yes | never |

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
If it does not appear, the file has an error that was swallowed. Run it directly with Python to see it.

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
   [`tools/builtin/__init__.py:28-41`](../tools/builtin/__init__.py#L28-L41).

Done. Schema, validation, hooks, approval and a screen panel all work. Tested output:
`a.txt: 17 bytes, 3 lines, modified 2026-12-15T17:27:45`.

### The checklist to recite while coding live
1. **Params** class, every field described.
2. **Tool** class: `name`, `description`, `kind`, `schema`, `execute`.
3. Parse: `Params(**invocation.params)`.
4. Paths always through `resolve_path(invocation.cwd, …)`.
5. Expected problems: `return ToolResult.error_result(...)` with a hint. Do not raise.
6. Limit the output, and say so when you cut it.
7. If it changes something: choose the right `kind`, and override `get_confirmation` to fill
   `affected_paths`, `diff` or `command`. **Safety only knows what you put there.**
8. Never block: `await`, or `asyncio.to_thread`.
9. Register it in `__init__.py`, in **both** places.

### Other changes

| I want to… | Where |
|---|---|
| Remove a tool for everyone | Delete it from the list in `tools/builtin/__init__.py` |
| Limit tools for one project | `allowed_tools = ["read_file", "grep"]` in `config.toml`, above any `[section]` |
| Give a tool its own screen panel | A new `elif name == …` in [`ui/tui.py:246`](../ui/tui.py#L246) |
| Give a tool access to settings | Already there: `self.config` |
| Let a tool remember things during a session | Keep state on `self`, as `TodosTool` does at [`tools/builtin/todo.py:21`](../tools/builtin/todo.py#L21) |

---

## Part 9: Interview questions

**Walk me through adding a tool.** Use the checklist above, and create it while you talk.

**How does the model know which tool to use?** From the name, description and schema in the `tools`
field. No code matches words to tools.

**Why return errors instead of raising?** The model is the only one who can fix its call. It needs to
read the problem.

**Why both `kind` and `is_mutating`?** `kind` is a category for colours and policy. `is_mutating` is a
decision for this particular call.

**Where would you add caching?** In `invoke`, for tools that are not mutating, keyed by name and
arguments, and cleared after any mutating call.

**What happens if the model calls `apply_patch`?** The system prompt recommends it
([`prompts/system.py:158`](../prompts/system.py#L158)), but no such tool is registered. The registry answers "Unknown tool" and then
the UI crashes (B8). It is a good example of a prompt and code drifting apart.

**How would you handle 200 tools?** Their schemas would fill the context and confuse the model. Show
only relevant ones per task, or offer one `search_tools` tool that reveals others on request.

## Recall check
1. What five members must a tool provide?
2. What are the seven steps of `invoke`?
3. Who reads `metadata`, and who reads `output`?
4. Why does `allowed_tools` not truly restrict a subagent today?
5. Which two places must you edit in `__init__.py`?

<details><summary>Answers</summary>

1. `name`, `description`, `kind`, `schema`, `execute`.
2. Find, validate, before hook, confirmation, approval, execute, after hook.
3. The UI reads `metadata`. The model reads `output`.
4. It filters the list shown to the model, but `invoke` never checks it.
5. The import, and the list in `get_all_builtin_tools`. (`__all__` too, for tidiness.)
</details>

**Sources:** [Anthropic, Writing effective tools for agents](https://anthropic.com/engineering/writing-tools-for-agents)
