<div align="center">

# ⚡ Get It Done


### The main objective of this repo is to learn how coding harnesses like Codex and Claude Code work and are engineered, by actually building one

**You say what you want. It reads your code, makes the change, runs it, and shows you the proof.**

![Python](https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white)
![Async](https://img.shields.io/badge/async-first-8A2BE2)
![LLM](https://img.shields.io/badge/LLM-any%20OpenAI--compatible%20API-10a37f)
![MCP](https://img.shields.io/badge/MCP-supported-orange)
![Status](https://img.shields.io/badge/status-actively%20building-brightgreen)

[Quickstart](#-quickstart) · [Features](#-what-it-can-do) · [How it works](#-how-it-works) · [Configuration](#-configuration) · [Commands](#-commands)

</div>

---

## 🎯 The objective

Most AI assistants hand you a snippet and walk away. **Get It Done** closes the loop:

```
 you ──► "add input validation to the signup form and make the tests pass"
          │
          ├─ 🔍 reads the code it needs
          ├─ ✏️  edits files, showing a diff for each change
          ├─ 🖥️  runs the tests in your shell
          ├─ 🔁 reads the failures, fixes them, runs the tests again
          └─ ✅ stops when the job is actually done
```

It is built from scratch in async Python: no agent framework, no magic. Every piece is
readable: the agent loop, the tool system, context compaction, the safety layer.

---

## ✨ What it can do

| | Capability | What that means for you |
|---|---|---|
| 🧰 | **14 built-in tools** | Read, write and edit files, search and outline code, run shell commands, search and fetch the web, keep todos and memory, ask you a question |
| 🔎 | **Code search that ranks** | `grep` puts the files that matter first and shows the functions around each match. It reads one function instead of a whole file, and understands the structure of 12 languages |
| 🧷 | **Knows who is affected** | When an edit changes a function's signature, the agent is told who calls it |
| 🧠 | **Any model, any provider** | Talks to any OpenAI-compatible API: OpenRouter, OpenAI, Groq, Ollama, vLLM. Switch in `config.toml`, no code |
| 🌊 | **Streaming, live tool view** | Watch the answer stream in, and see every tool call render as it happens |
| 🗜️ | **Smart context management** | Counts tokens, prunes old tool output and compacts history automatically, so long sessions don't hit the context limit |
| 🛡️ | **Safety first** | Approval policies, dangerous-command detection, path checks, and secrets stripped from the shell environment |
| 🔁 | **Loop detection** | Notices when the agent repeats itself and breaks the cycle |
| 🤖 | **Subagents** | Hands focused jobs to specialists: a *codebase investigator* and a *code reviewer* |
| 🔌 | **MCP integration** | Plug in any Model Context Protocol server over stdio, streamable HTTP or SSE |
| ✅ | **Facts next to "done"** | After a change, you see which tests, builds or programs ran since then and how they ended. Open to-dos and syntax errors go back to the agent |
| 🪝 | **Hooks** | Run your own scripts before or after the agent, before or after each tool, or on error |
| 💾 | **Sessions & checkpoints** | Save a conversation, resume it later, or go back to a checkpoint with its files |
| ❓ | **Questions** | If your request can mean different things, the agent asks you one question, with answers to pick from or your own words. In a script it decides itself and says what it assumed |
| 🗺️ | **Plan mode** | `/plan <request>`: the agent looks, asks what is open and shows a plan, and changes nothing until you say yes. The plan is checked against your project first: files exist and were read, users of a changed function are not forgotten. After the yes every promised case is asked about, and you see where the work left the plan |
| 🔄 | **Background commands** | A server, a watcher or a long build runs while the agent works. It reads the new output, waits for a text such as "ready", and hears when the command ends. Everything stops with the session |
| ✅ | **Check before "done"** | A fresh agent that knows only your request and the changes runs each case you asked for. A case that fails goes back to work, and as long as one fails the run does not end as done. The harness compares what was expected with what came out, so no model decides it. It costs extra tokens, `/check off` ends it |
| ↩️ | **Undo** | `/undo` takes back what the last request did to your files, also what its commands did. It never touches your git repository and warns if you changed a file since |
| 🧩 | **Custom tools** | Put a Python file in `.ai-agent/tools/` and the agent discovers it on start, once you trust the folder |

---

## 🚀 Quickstart

```bash
# 1. Clone
git clone https://github.com/mo171/CodingAgent.git
cd CodingAgent

# 2. Create a virtual environment and install dependencies
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt

# 3. Create your config
cp .ai-agent/config.example.toml .ai-agent/config.toml
# then open .ai-agent/config.toml and paste your key into api_key = ""

# 4. Get it done
python main.py
```

**One-shot mode:** pass a prompt and the agent runs it once, then exits:

```bash
python main.py "find every TODO in this repo and group them by file"
python main.py --cwd ../my-other-project "explain how auth works here"
```

---

## 🧭 How it works

```mermaid
flowchart LR
    U([You]) --> CLI[main.py<br/>Click CLI + Rich TUI]
    CLI --> A[Agent loop]
    A --> CM[Context manager<br/>tokens · pruning · compaction]
    A --> LLM[LLM client<br/>streaming · retries]
    LLM --> API[(Any OpenAI-compatible API)]
    A --> S{Safety &<br/>approval}
    S --> T[Tool registry]
    T --> B[Built-in tools]
    T --> M[MCP servers]
    T --> SA[Subagents]
    A -. events .-> CLI
    A -. triggers .-> H[Hooks]
```

The agent never prints anything itself. It **yields typed events**, and the TUI decides how
to show them. That one design choice keeps the brain and the UI fully decoupled.

---

## 🔧 Configuration

### 1. Model, provider and API key → `config.toml`

Everything you need to get going is in one file, `.ai-agent/config.toml`. Copy it from
[`config.example.toml`](.ai-agent/config.example.toml) and fill in three lines:

```toml
[model]
name = "mistralai/devstral-2512:free"
base_url = "https://openrouter.ai/api/v1"
api_key = "your-key"
```

| Setting | Required | What it does |
|---|:---:|---|
| `api_key` | ✅ | Your provider API key. The file is git-ignored, never commit it |
| `base_url` | ✅ | API endpoint of any OpenAI-compatible provider (left out: OpenAI) |
| `name` | | Model to use (default: `mistralai/devstral-2512:free`) |

**Other ways to set them**, strongest first:

| Way | Good for |
|---|---|
| `/model <name>` while the agent runs | Trying another model in this session |
| `.ai-agent/config.toml` in the working directory | **The normal way** |
| `config.toml` in your OS config dir | One key for every folder, for example with `--cwd` |
| `MODEL`, `BASE_URL`, `API_KEY` exported in your shell | CI and servers. Used only for what the files leave out |

```bash
export API_KEY="your-key"            # PowerShell: $env:API_KEY = "your-key"
python main.py
```

With `--cwd ../other-project`, the agent reads `.ai-agent/config.toml` from *that* folder. To use your key
everywhere, put the same `[model]` section in the OS config file:

| OS | File |
|---|---|
| Windows | `%LOCALAPPDATA%\ai-agent\ai-agent\config.toml` |
| macOS | `~/Library/Application Support/ai-agent/config.toml` |
| Linux | `~/.config/ai-agent/config.toml` |

### 2. Project name and objective → `.env` (optional)

Copy [`.env.example`](.env.example) to `.env` to change them. The model, base URL and API key are **not** read from `.env`.

| Variable | What it does |
|---|---|
| `PROJECT_NAME` | Name shown in the welcome banner (default: `Get It Done`) |
| `PROJECT_OBJECTIVE` | One-line mission shown under the banner title |
| `HOOK_LOG_PATH` | Where the example hook script logs (default: `.ai-agent/hook.log`) |

### 3. Behaviour → `config.toml`

Settings are merged in this order, last wins:

1. **System config:** `config.toml` in your OS config dir (see the table above)
2. **Project config:** `.ai-agent/config.toml` in the working directory (git-ignored,
   start from [`config.example.toml`](.ai-agent/config.example.toml))
3. **`AGENT.MD`** or **`AGENTS.md`** in the working directory is loaded as developer instructions

```toml
approval = "on-request"     # on-request · on-failure · auto · auto-edit · never · yolo
max_turns = 100
hooks_enabled = true
data_dir = "~/my-agent-data" # memory, sessions, checkpoints, traces (default: OS user data dir)
checks = ["npm test"]       # how this project is tested (default: found from its files)
trace = true                # write every run to data_dir/traces, to explain failures afterwards

[model]
temperature = 0

[code_index]
enabled = true              # false: no code_outline, and no list of your functions in data_dir

[[hooks]]
name = "lint_after_edit"
tools = ["edit", "write_file"]
trigger = "after_tool"      # before_agent · after_agent · before_tool · after_tool · on_error
command = "ruff check ."

[mcp_servers.filesystem]
command = "npx"
args = ["-y", "@modelcontextprotocol/server-filesystem", "/path/to/project"]
```

---

## 💻 Commands

Type these in interactive mode:

| Command | Does |
|---|---|
| `/help` | Show all commands |
| `/model <name>` | Switch model mid-session |
| `/approval <mode>` | Change how much the agent asks before acting |
| `/tools` · `/mcp` | List available tools, MCP server status |
| `/stats` | Token usage and session statistics |
| `/save` · `/sessions` · `/resume <id>` | Persist and reload conversations |
| `/plan <request>` | Look and plan, change nothing until you approve. `/plan` alone only switches it on |
| `/plan go` | Start the last plan |
| `/act` | Leave plan mode without a plan |
| `/check on` · `/check off` | Whether the work is tried before it counts as done |
| `/stop` | End the commands that run in the background |
| `/undo` | Take back what the last request did to the files. Again: the one before |
| `/checkpoint [name]` · `/checkpoints` · `/restore <id>` | Save the conversation and the files, and go back to them |
| `/config` · `/clear` · `/exit` | Inspect config, reset history, quit |

---

## 🗂️ Project map

```
├── main.py              # CLI entry point and interactive loop
├── agent/               # the run and its outcome, events, sessions, trace
├── client/              # streaming LLM client + response types
├── context/             # the conversation, summaries, long results
├── tools/
│   ├── builtin/         # the 14 built-in tools, and present_plan for plan mode
│   ├── search/          # ranking, outlines, who uses a function
│   ├── mcp/             # MCP client + tool adapters
│   ├── subagents.py     # codebase investigator, code reviewer
│   └── discovery.py     # loads custom tools from .ai-agent/tools/
├── codeindex/           # syntax trees (tree-sitter) and the SQLite index
├── workspace/           # the only door to files and commands: what was read, what changed
├── safety/              # what a call does, whether it may run, which folders are trusted
├── hooks/               # hook runner
├── prompts/             # modular system prompt
├── config/              # pydantic config models + TOML loader
├── ui/                  # Rich terminal UI
├── tests/               # test suite with a scripted model, no network needed
├── evals/               # does it solve real tasks? how good is code search?
└── learning/            # deep-dive notes on how every part works
```

---

## 🧪 Tests

```bash
python -m unittest
```

The language model is replaced by a script, so the tests are fast, free and need no API key. GitHub runs them on
Windows and Linux after every push.

Three of them guard against old faults coming back:

| File | What it does |
|---|---|
| `tests/test_faults.py` | One test per known fault. Those not fixed yet show as *skipped: open fault*. When one is fixed, its test fails until the mark is removed |
| `tests/test_random_runs.py` | Random trouble (cut-off replies, errors, huge results, Ctrl+C) against fixed rules. `RANDOM_RUNS=2000` tries more, `RANDOM_SEED=7` repeats one |
| `tests/test_structure.py` | Reads the code: who may write files, start processes, change the history |

**Is the search any good?** `python evals/run_commits.py <path to a git project>` takes real commits as an exam: the message is
the request, the changed files are the right answer. On 105 commits that were not used for tuning, a needed file is shown in 70% of
the searches, with 949 tokens on average. How it works, what was tried and what was dropped (vectors, for example):
[learning/18](learning/18-code-search.md).

**Does it solve real tasks?** `python evals/run_tasks.py` lets the agent fix 12 faults this project once had. It gets the old code and
the words of a user, and a check it never sees decides. This uses your model and costs money, so it stops after 5 million tokens
unless you say otherwise (`--tokens`). It counts what was solved, and also how often the agent said "done" when it was not.
`--harness <commit>` tries an older version of the agent, `--report` shows all results side by side, and `--prove` checks the tasks
themselves without a model. Tasks from your own projects go into `evals/tasks.local`, which git ignores: one project alone says little
about others. The agent works in a temporary copy, but with your rights: see the top of the file.

---

## 🔐 Security notes

- Your API key comes from `config.toml`, or from an exported `API_KEY`. None are hardcoded.
- The local `.ai-agent/config.toml`, `.env` and `.env.*` are git-ignored.
- The agent asks before it reads `.env`, key files, `.ai-agent/config.toml` or anything outside the project. `grep` never shows their lines.
- Each session is written to `data_dir/traces` (the newest 50 are kept): requests, replies, commands and their output, without your
  API key. They stay on your computer, but can hold anything the agent has read. Turn it off with `trace = false`.
  Results too long to show are kept in `data_dir/results` for the newest 20 sessions.
- The code index in `data_dir` holds the names and signatures of your functions, not their code. It stays on your computer. Turn it off
  with `[code_index] enabled = false`.
- A project can bring tools, hooks, MCP servers and an approval mode in `.ai-agent/`. They count only after you trusted the folder: the
  agent asks once at the start, and again when they change. In a script, use `--trust`.
- The shell tool strips variables matching `*KEY*`, `*TOKEN*` and `*SECRET*` before it runs a command.
- By default (`approval = "on-request"`) the agent asks before it runs an unknown shell command, overwrites a
  file, or writes outside the working directory. New files and edits inside it are applied directly and shown as a diff.
- If nobody can be asked, for example in a script, those actions are refused. Use `approval = "auto"` to allow them.
- Web tools run without asking. MCP tools ask, unless the server marks them as read-only or you set `trusted = true` for it.
- There is no sandbox: an approved command can do whatever your user account can.

---

## 📚 Want to understand the internals?

The [`learning/`](learning/README.md) folder walks through the whole codebase: the
architecture, a file-by-file map, the advanced Python it uses, one course each on the agent loop, tools,
context engineering, memory, subagents, MCP, hooks, config and safety, and the bugs found along the way.

---

<div align="center">

**Built from scratch, one tool call at a time.** ⭐ Star it if it helps you get things done.

</div>
