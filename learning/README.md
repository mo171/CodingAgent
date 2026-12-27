# Get It Done: the complete course

This folder teaches you two things at once: **how coding agents work in general**, and **exactly
how this repo builds one**. Every file is a small course on its own. Each one starts with the idea,
then walks your code line by line, then shows you how to change it.

> Written on 15 Dec 2026, after a bug-fixing round. Course 18 and the changes it describes are from 19 Dec. Behaviour described as "measured" or "verified" comes from
> running this code with a scripted model. Recipes marked "tested" were run on a copy of the repo.


> **Under construction (Dec 2026).** The harness is being rebuilt step by step. The text follows each step, but links
> with line numbers into `agent/`, `client/`, `context/`, `tools/`, `hooks/` and `safety/` can point to the wrong line until it is done.

---

## Run it

```powershell
.venv\Scripts\python.exe main.py
```
```powershell
.venv\Scripts\python.exe -m unittest
```
The second command runs all tests. Run it after every change you make while learning.

---

## The files

| # | File | The question it answers |
|---|---|---|
| 01 | [Architecture and flow](01-architecture-and-flow.md) | What are the parts, and what happens from keypress to answer? |
| 02 | [File-by-file map](02-file-by-file-map.md) | What does each file do, who imports it, what breaks if I change it? |
| 03 | [Python in this repo](03-python-advanced-syntax.md) | Which Python features are used, and why here? |
| 04 | [LLM client and streaming](04-llm-client-and-streaming.md) | How do bytes from the API become typed events? |
| 05 | [The agent and its ReAct loop](05-agent-and-react-loop.md) | How does the model think, act, observe and stop? |
| 06 | [Tools](06-tools.md) | How is a tool made, registered, described, called and answered? |
| 07 | [Context engineering](07-context-engineering.md) | What does the model see, and what happens when it gets too big? |
| 08 | [Memory](08-memory.md) | What is remembered, where is it saved, and for how long? |
| 09 | [Subagents](09-subagents.md) | How does one agent run another? |
| 10 | [MCP](10-mcp.md) | How do tools from other programs plug in? |
| 11 | [Hooks](11-hooks.md) | How do outside scripts react to the agent? |
| 12 | [Config](12-config.md) | Where does each setting come from, and who wins? |
| 13 | [Safety and approval](13-safety-and-approval.md) | What may run without asking? |
| 14 | [Orchestration](14-orchestration.md) | How does all of it work together, thread by thread? |
| 15 | [Bugs and gaps](15-bugs-and-gaps.md) | What was broken, how was it proven, how was it fixed, what is still open? |
| 16 | [Interview drills](16-interview-drills.md) | Can I locate, predict, build and defend it? |
| 17 | [Revision sheet](17-revision.md) | Everything on one page the night before |
| 18 | [Code search](18-code-search.md) | How does it find the right files, and how do we know? |

**Reading order:** 01, then 05, 06, 07 (the heart), then 14 and 18. After that, go in any order. Finish
with 15 and 16. Keep 17 for revision.

**How to make it stick:** read one section, close it, open the real source file, and explain the
code out loud. Each course ends with a *Recall check*. If you cannot answer it without looking,
re-read that section.

---

## The control map: "I want to change X, where do I go?"

Learn this table by heart. It is the fastest way to look like you own the repo.

| I want to… | Open | Also touch |
|---|---|---|
| Add a tool for this repo | `tools/builtin/<new>.py` | `tools/builtin/__init__.py` (import **and** list), optionally `ui/tui.py` |
| Add a tool without touching the repo | `.ai-agent/tools/<new>.py` | nothing: discovery finds it |
| Change what the model is told about a tool | the tool's `description` and its `Field(description=…)` | nothing |
| Change the agent's personality or rules | `prompts/system.py` | nothing |
| Give project-specific instructions | `AGENT.MD` in the working directory | nothing |
| Change the loop (turn limit, parallel tools, stop rule) | `agent/run.py`, `next_step` | `config/config.py` for `max_turns` |
| Change when old tool output is cleared | `context/conversation.py`, the two `PRUNE_` constants | nothing |
| Change when history is summarised | `Run._make_room` in `agent/run.py`, `Conversation.limit` | `context_window` in `config/config.py` |
| Change how it is summarised | `prompts/system.py`, `get_compression_prompt` | `context/summary.py` |
| Change what is remembered across sessions | `tools/builtin/memory.py` (write) | `agent/session.py`, `_load_memory` (read) |
| Change what `/undo` can bring back | `workspace/history.py`, the two `MAX_` constants | `workspace/workspace.py`, `watch` |
| Change what is saved by `/save` | `agent/persistence.py`, `SessionSnapshot` | `main.py` (`/save`, `/checkpoint`, `/resume`, `/restore`) |
| Change which files a search shows first | `tools/search/ranking.py` | check with `evals/run_commits.py` |
| Add a programming language | `codeindex/languages.py` | `requirements.txt`, `tests/test_codeindex.py` |
| Add a subagent | `tools/subagents.py`: a definition and the list | nothing |
| Connect an MCP server | `.ai-agent/config.toml`, `[mcp_servers.<name>]` | nothing |
| Run a script on an event | `.ai-agent/config.toml`, `[[hooks]]` | nothing |
| Add a new hook event | `config/config.py` (`HookTrigger`) | `hooks/hook_system.py`, and the place that fires it |
| Add a setting | `config/config.py`, class `Config` | the code that reads it |
| Change what needs permission | `safety/approval.py` | `tools/registry.py` (builds the context), the tool's `get_confirmation` |
| Add a slash command | `main.py`, `_handle_command` | `ui/tui.py`, `show_help` |
| Show something new on screen | `agent/events.py` (event) | `agent/agent.py` (yield), `main.py` (route), `ui/tui.py` (draw) |
| Switch model or provider | `.ai-agent/config.toml`, `[model]`: `name`, `base_url`, `api_key` | nothing |

---

## The 60-second pitch

> "It's a terminal coding agent in async Python with no agent framework. You type a request, and an
> agent loop sends the conversation and the tool schemas to any OpenAI-compatible model. If the
> model asks for tools, the registry validates the arguments, runs hooks and the approval check,
> executes the tool, and the result goes back into the conversation. That repeats until the model
> answers without asking for a tool.
>
> Around that loop I have a context manager that clears old tool output and summarises history when
> the window fills up, persistent memory, saved sessions, two subagents that work in their own
> context, MCP support for external tools, and hooks for running scripts on events. The agent never
> prints. It yields typed events and the terminal UI renders them, so the brain and the interface
> are separate."

Then show how you work: *"It went through a hard testing round that found about 50 bugs. The streaming parser dropped tool arguments
that arrived in fragments, and the approval check let unknown shell commands through. Both are fixed, with tests
that fail on the old code."* That second half is what makes the first half believable.
And know the open limits: no sandbox, tools run one after another, no evaluation with a real model.
