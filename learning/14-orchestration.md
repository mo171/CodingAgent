# 14 · Orchestration: how everything works together

The other courses look at one part each. This one puts them in motion. Read it after 05 to 13. When you can
tell these stories from memory, with file names, you own the repo.

---

## 1. The conductor and the orchestra

**`Run` is the conductor.** It plays no instrument. It does not read files, count tokens, judge
safety or draw. It only decides *who plays next*:

```
                          ┌──────────────── Run ──────────────────┐
                          │             (agent/run.py)            │
                          └┬───────┬────────┬────────┬───────┬────┘
        "what does it see?"│       │"think" │"act"   │"stuck?"│"too big?"
                           ▼       ▼        ▼        ▼        ▼
                    ContextManager LLMClient Registry  Progress    ChatCompactor
                           ▲                 │
                           │      ┌──────────┼───────────┬──────────────┐
                    prompts/system │          │           │              │
                    user memory  HookSystem ApprovalManager           the tool
                                                         │   built-in · custom · MCP · subagent
                                                         ▼                           │
                                                   TUI asks you                      ▼
                                                                          another Run
```

Three ideas let this stay small:

| Idea | Effect |
|---|---|
| **Everything the model can do is a `Tool`** | MCP servers and whole subagents need no special code in the loop |
| **Everything that happens is an event** | Terminal, subagent or test can all listen |
| **Everything the model knows is in the message list** | Summaries, warnings, results and memory all enter through one door |

**The message list is the meeting point.** The parts hardly ever call each other. They communicate by
changing what the model sees next.

---

## 2. The complete timeline of one turn

| Phase | Who acts | What changes |
|---|---|---|
| 0 | `Session.increment_turn` | turn count |
| 1 | `ContextManager.needs_compression` → `ChatCompactor` | perhaps the whole history |
| 2 | `ToolRegistry.get_schemas` | nothing: reads the tools |
| 3 | `ContextManager.get_messages` | nothing: reads the history |
| 4 | `LLMClient.chat_completion` → events → `TUI` | the screen |
| 5 | `ContextManager.add_assistant_message` | + 1 message |
| 6 | `next_step`: finish, ask again, or go on with the tools | perhaps + 1 note, or the outcome |
| 8 | `ToolRegistry.invoke`: validate → `HookSystem` → `ApprovalManager` → tool → `HookSystem` | the outside world |
| 9 | `Progress.record`, then `ContextManager.add_tool_result` | + 1 message per call, perhaps with a warning |
| 10 | `Progress.end_turn` | perhaps the outcome *stopped* |
| 11 | `set_latest_usage`, `prune_tool_outputs` | perhaps old results emptied |

Then back to 0.

---

## 3. Story one: an ordinary edit

*"Rename `foo` to `bar` in utils.py"*

```
Turn 1   model: grep("foo")
         registry: read-only → no approval → runs
         history: user · assistant(grep) · tool(3 matches)
Turn 2   model: read_file("utils.py")
         history: … · assistant(read_file) · tool(numbered lines)
Turn 3   model: edit(old="foo", new="bar")
         tool:   "old_string found 3 times … set replace_all"      ← an error, as a result
Turn 4   model: edit(…, replace_all=true)                          ← it corrected itself
         registry: write, inside the folder → approved. The panel shows a diff.
Turn 5   model: "Renamed foo to bar in 3 places."   no tool call → finished
```
**Where orchestration shows:** turn 3 failed, and *no code handled the failure*. The tool explained it, the
registry passed it on, the history carried it, and the model fixed it. The system recovers because
errors travel the same road as results.

---

## 4. Story two: delegating to a subagent

*"Review the auth module for bugs"*

```
PARENT loop, turn 1
  model → subagent_code_reviewer(goal="Review auth/ …")
  registry.invoke                        the same seven steps as any tool
    SubagentTool.execute
      config copied: max_turns=10, three tools
      ┌── CHILD Agent ─────────────────────────────────────────┐
      │ own Session: own history, own registry, own MCP links  │
      │ turn 1: list_dir  turn 2: read_file ×3  turn 3: answer │
      │ events go to SubagentTool, NOT to your screen          │
      └────────────────────────────┬───────────────────────────┘
      "Sub-agent 'code_reviewer' completed … Result: …"
  history gains ONE tool message
PARENT loop, turn 2
  model reads the report and answers you
```
**Where orchestration shows:** a loop inside a tool inside a loop. Because `Agent.run` is a generator, the
CLI and `SubagentTool` can use it in different ways without it knowing.

---

## 5. Story three: an MCP tool

```
start-up   config.toml → MCPManager → MCPClient → server process starts
           server lists "create_issue" → MCPTool named "github__create_issue" → registry
           the ContextManager is built AFTER this, so the prompt lists it too
turn       model → github__create_issue({…})
           registry.invoke → MCPTool.execute → MCPClient.call_tool("create_issue") → server → text
           ToolResult → tool message
exit       Agent.__aexit__ → MCPManager.shutdown → process stops
```
From the registry onwards, nothing knows that this tool lives in another program.

---

## 6. Story four: a very long session

```
turn 1…30   history grows. Every result is counted as it arrives.
turn 31     tool results pass 40,000 tokens, with more than 20,000 behind them
            PRUNE: the oldest are emptied. The model still sees that it read those files.
turn 32     it needs one again → it simply calls read_file again
turn 70     the provider reports 205,000 tokens, above 80% of 256,000
turn 71     before thinking: COMPACT
              history → text → model writes a structured summary
              history becomes: summary · "understood" · "continue"
            then the same turn goes on normally with a small history
tomorrow    memory.set("test_framework") from turn 12 is in the new session's system prompt
            /resume brings back the conversation, if you used /save
```
**Four lifetimes work together:** pruning handles minutes, compaction handles hours, saved sessions handle
days, user memory handles everything after.

---

## 7. Story five: when things go wrong

| Trouble | Who notices | What happens | Does the agent go on? |
|---|---|---|---|
| The model writes bad arguments | `validate_params` | An error result | Yes, the model retries |
| A tool raises | `invoke`, [`tools/registry.py:146`](../tools/registry.py#L146) | `Internal error: …` | Yes |
| You say no | `ApprovalManager` | `User rejected the operation` | Yes, the model tries another way |
| Rate limit, server error | `next_step` | Waits 1, 2, 4 seconds | Yes, if it recovers |
| The API fails for good | `next_step` | `on_error` hooks, `ERROR` event → red text | This request ends. The history stays valid |
| The model repeats itself | `Progress` | A warning, then *stopped* | Until the 5th time |
| The reply is cut off or empty | `next_step` | Asked to go on | 3 times, or twice |
| It never finishes | `max_turns` | Error event | Stops |
| You press Ctrl+C | `CLI._handle_ctrl_c` | The request's task is cancelled and its processes are stopped | Back to the prompt |
| Summarising fails | `ChatCompactor` | Carries on with the full history | Yes |
| An MCP server is down | `gather(return_exceptions=True)` | Its tools are missing | Yes |
| A hook fails | `_run_hook` | The error is printed | Yes |

**The rule behind the table:** *problems the model can fix go to the model, as text. Problems only a person
can fix go to the person, as an event.*

---

## 8. What runs at the same time?

People expect "threads" here. Be exact:

- There is **one event loop in one thread**. Work that would block it goes to a helper thread: the library of
  `web_search`, and reading many files in `grep`, `glob`, the code index and the note after an edit.
- Async means **taking turns while waiting**, not running at the same instant.

| Really overlaps | Runs in sequence |
|---|---|
| MCP servers connecting (`gather`) | Tool calls within a turn |
| MCP servers disconnecting | Subagents |
| | Hooks, one by one |
| | Turns |

Child **processes** (shell commands, hooks, MCP servers) do run in parallel with Python, but the loop waits
for shell commands and hooks to finish.

**While the model is streaming, could something else happen?** Yes, the event loop is free between chunks.
Today nothing uses that chance. A spinner, or a "press Esc to stop" listener, would go there.

---

## 9. Who may change what

When a bug appears, this table tells you where to look.

| State | Changed only by |
|---|---|
| `_messages` | `ContextManager`, called by the loop, and by `main.py` during resume |
| `_system_prompt` | `ContextManager.__init__` |
| `_tools` | `create_default_registry`, `discover_all` |
| `_mcp_tools` | `MCPManager.register_tools` |
| `total_usage` | `add_usage`, from the loop |
| `config` | `load_config`, then `/model` and `/approval` |
| `agent.session` | `Agent.__init__`, `/resume`, `/restore`, `__aexit__` |

So: *"The model has forgotten something"* is a question for `ContextManager` only. *"A tool is missing"* is
a question for registration only. That is what good separation buys you.

---

## 10. The hidden agreements

Parts that never import each other but must still agree. These break silently, so know them.

| Agreement | Between |
|---|---|
| Line format `     1\|code` | [`tools/builtin/read_file.py:135`](../tools/builtin/read_file.py#L135) and [`ui/tui.py:185`](../ui/tui.py#L185) |
| `metadata` keys such as `shown_start`, `matches`, `entries` | each tool and its panel in `ui/tui.py` |
| Event `data` keys | `agent/events.py` and [`main.py:171-212`](../main.py#L171-L212) |
| `ToolKind` values and style names `tool.<kind>` | [`tools/base.py:18`](../tools/base.py#L18) and [`ui/tui.py:37-42`](../ui/tui.py#L37-L42) |
| The shape of saved memory | `load_user_memory` in `memory.py`, and [`agent/session.py:54`](../agent/session.py#L54) |
| Tool names written in the prompt | `prompts/system.py` and the registry. This broke once (`apply_patch`), so a test guards it |
| Snapshot fields | `persistence.py`, and `_create_snapshot` and `_load_snapshot` in `main.py` |
| Names beginning `subagent_` | [`tools/subagents.py:32`](../tools/subagents.py#L32) and [`prompts/system.py:229`](../prompts/system.py#L229) |

---

## 11. Change scenarios: which parts move together

**"Add streaming progress for long shell commands."**
`shell.py` reads output line by line → needs a way to send events from inside a tool → a callback on
`ToolInvocation` → a new `TOOL_CALL_OUTPUT` event → `main.py` → `ui/tui.py`. The loop is the hard part:
it is waiting for `invoke`, so use an `asyncio.Queue` that it can read at the same time.

**"Add a planning mode, where the agent may not change anything."**
Config flag → at [`agent/agent.py:56`](../agent/agent.py#L56) send only tools that do not mutate → enforce the same in `invoke` →
a section in the prompt → a `/plan` command.

**"Make a web version."**
Keep everything. Replace `main.py` and `ui/` with a server that sends each `AgentEvent` to the browser. The
only difficulty is approval: the callback is a normal function that returns at once, and a browser answer
takes time. Make it async (`Callable[..., Awaitable[bool]]`) and await it at [`tools/registry.py:137`](../tools/registry.py#L137).

**"Let people undo the agent's edits."**
Every edit already produces a `FileDiff` with the old content. Keep them in a list on the session, and add
`/undo`, which writes `old_content` back. Two files: `agent/session.py` and `main.py`.

---

## 12. Tell it in two minutes

> "The centre is a loop in `agent.py`. Each turn it asks the context manager for the message list and the
> registry for the tool schemas, and streams a reply from the model. If there are no tool calls, it's done.
> Otherwise each call goes through one door, `registry.invoke`: validate, hooks, approval, execute. Results
> go back into the message list, and it goes round again.
>
> What keeps it simple is that everything the model can do is a `Tool`. MCP servers are adapted into tools.
> Subagents are tools whose execute method runs another copy of the same loop with its own context.
>
> Everything that happens is an event, so the loop doesn't know whether a terminal or a parent agent is
> listening. And everything the model knows is in the message list, so pruning, summaries, loop warnings
> and memory all work by changing that list.
>
> Errors follow the same path as results. If a tool fails, the model reads why and tries again. That's
> what makes it feel like an agent and not a script."

## Recall check
1. What does the loop itself do, and what does it leave to others?
2. Through which single door does every piece of knowledge reach the model?
3. Which two operations truly overlap in time?
4. Name four hidden agreements.
5. Which problems go to the model, and which to the person?

<details><summary>Answers</summary>

1. It decides who acts next. Everything else is delegated.
2. The message list, built by `get_messages`.
3. Connecting and disconnecting MCP servers.
4. Any four from section 10.
5. Those the model can fix go to the model as tool results. The rest go to the person as events.
</details>
