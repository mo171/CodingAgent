# 09 · Subagents

**You will learn:** why one agent would start another, when that is a mistake, and how this repo does it
in a single 148-line file.

---

## Part 1: The idea

### The problem they solve
Ask an agent "where is login handled?" It may read fifteen files to find one answer. All fifteen now sit in
its context for the rest of the conversation, costing tokens and distracting it.

A **subagent** does that search in its **own, separate context window**. It reads the fifteen files, writes
two sentences, and disappears. The parent only ever sees the two sentences.

```
PARENT  [history ........ "find login" → "It's in auth/login.py:40" ...]   small and clean
                               │                  ▲
                               ▼                  │ only the final text
CHILD                  [goal, file 1, file 2, ... file 15, answer]          thrown away
```
**The main reason for subagents is context isolation.** Speed and specialisation are extra benefits.

### What you gain and what you pay

| Gain | Cost |
|---|---|
| The parent's context stays clean | Many more tokens. Anthropic measured multi-agent systems at about 15 times the tokens of a chat |
| A focused prompt and fewer tools | The child knows **nothing** except its goal |
| Independent jobs could run at the same time | Harder to debug |
| A safer tool set, such as read-only | Detail is lost in the summary |

### When to use one
- **Yes:** exploring, reviewing, researching. Lots of reading, a short answer.
- **No:** small tasks, or steps that depend on each other closely. Two agents editing the same feature will
  make conflicting choices.

### The golden rule
The child cannot see your conversation. So the goal must contain everything: what to find, where to look,
and what form the answer should take. Compare:
- Weak: *"check the auth bug"*
- Strong: *"In `auth/`, find why `refresh_token` returns None for expired sessions. Return the file, the
  line and the cause in under 100 words."*

---

## Part 2: How this repo does it

### The clever idea: a subagent is just a tool
`SubagentTool` extends `Tool` ([`tools/subagents.py:25`](../tools/subagents.py#L25)). So the loop, the registry, the hooks and the UI
need **no special code**. The parent model sees a tool with one parameter, `goal`. Inside `execute`, that
tool happens to run an entire agent.

| Piece | Where | What it is |
|---|---|---|
| `SubagentParams` | [`tools/subagents.py:9`](../tools/subagents.py#L9) | One field: `goal` |
| `SubagentDefinition` | [`tools/subagents.py:16`](../tools/subagents.py#L16) | Name, description, instructions, allowed tools, limits |
| `SubagentTool` | [`tools/subagents.py:25`](../tools/subagents.py#L25) | Runs any definition |
| Two definitions | [`tools/subagents.py:153-184`](../tools/subagents.py#L153-L184) | The specialists |

**Definition and runner are separate.** A new specialist is data, not code.

### The two specialists

| | `codebase_investigator` | `code_reviewer` |
|---|---|---|
| Tools | `read_file`, `grep`, `glob`, `list_dir`, `search_code`, `code_outline` | `read_file`, `grep`, `list_dir`, `search_code`, `code_outline` |
| Turns | 20 | 10 |
| Time | 600 s | 300 s |
| Job | Answer questions about the code | Find problems in code |

### `execute`, step by step ([`tools/subagents.py:69-150`](../tools/subagents.py#L69-L150))
1. **Import `Agent` here**, not at the top, to avoid a circular import.
2. **Copy the config** with `model_copy(deep=True)`, then change `max_turns` and `allowed_tools`. The parent's
   object is untouched. A child never gets a tool that its parent may not use
   ([`tools/subagents.py:43`](../tools/subagents.py#L43)).
3. **Write the prompt:** the specialist's instructions, then the goal, then rules such as "be concise".
   It is sent as the child's *user* message. The child's *system* prompt is the normal one.
4. **Run:** `async with Agent(subagent_config) as agent`, and read its events.
5. **Collect:** the names of tools used, and the latest text.
6. **Stop** when the time limit passes. `wait_for` also interrupts a model call or tool that hangs
   ([`tools/subagents.py:130`](../tools/subagents.py#L130)).
7. **Return** a short report as a `ToolResult`.

### What was measured

| Request | Messages sent | Tools offered |
|---|---|---|
| Parent asks | 2 | 13 |
| Child, turn 1 | **2** | **4** |
| Child, turn 2 | 4 | 4 |
| Parent continues | 4 | 13 |

The child starts with two messages (system prompt and goal). It never sees the parent's history. The
parent gained one assistant message and one tool result, however much the child read.

### What the child shares and does not share

| Shared | Not shared |
|---|---|
| Model, API key, working directory, hooks, approval *mode* | Conversation, todos, loop detector, token totals |
| The approval callback: you are asked in the same way | |
| Saved user memory (read from disk) | |
| MCP server settings | MCP **connections**: the child opens its own, which is slow |

### Can a subagent start a subagent?
Not in practice. Neither specialist has a subagent in its allowed tools. If you define one with
`allowed_tools=None`, it will see all of them, and could start more. Always set the list.

---

## Part 3: Weak points

1. **You see nothing while it runs.** The child's events are collected, not forwarded.
2. **Its tokens are not counted.** Verified: the parent's total covered only the parent's own two calls.
3. **They run one at a time**, because the loop runs tools in sequence, and `is_mutating` is always true.

### The safety bug that was here (B7)
`allowed_tools` used to hide tools from the child without forbidding them, and the child had no approval
callback, so every question was answered "yes". A "read-only" investigator could overwrite a file. Two halves
fixed it: `invoke` checks the list ([`tools/registry.py:76`](../tools/registry.py#L76)), and the callback is passed down through
`ToolInvocation`. A model rarely asks for a tool it was not shown, but a malicious file could suggest it.

---

## Part 4: Change it yourself

### Add a specialist (tested)
One file, two places. In `tools/subagents.py`:
```python
TEST_WRITER = SubagentDefinition(
    name="test_writer",
    description="Writes unit tests for a given module and runs them",
    goal_prompt="""You are a testing specialist.
Read the target module, then write focused unit tests in the tests/ folder.
Run them with the shell tool and fix the tests until they pass.
Never modify the code under test. Report what you covered and any bug you found.""",
    allowed_tools=["read_file", "grep", "glob", "list_dir", "write_file", "edit", "shell"],
    max_turns=25,
)
```
and add `TEST_WRITER` to the list at [`tools/subagents.py:187-191`](../tools/subagents.py#L187-L191). It appears as `subagent_test_writer`.

It can write and run commands, so the normal approval rules apply, and you will be asked when they say so.

### Other changes

| I want to… | How |
|---|---|
| Use a cheaper model for children | Add `model: str \| None` to the definition. In `execute`: `subagent_config.model_name = …` |
| Count the child's tokens | Before the `async with` ends, read `agent.session.context_manager.total_usage` and put it in `metadata` |
| Avoid reconnecting MCP | `subagent_config.mcp_servers = {}` |
| Show progress | Give `SubagentTool` a callback, and call it for each child event |

---

## Part 5: Interview questions

**Why make it a tool rather than a special feature?** The model already knows how to choose and call tools,
and every layer already knows how to run one. It needed no change to the loop.

**How does the result come back?** As the text of one `tool` message, like any other tool.

**What goes wrong with multi-agent systems?** Vague goals, duplicated work, conflicting decisions, and cost.
The fix is a precise brief and using them only where the work really is separate.

**How would you run three at once?** Use `asyncio.gather` in the loop. Each child has its own `Session`, so
nothing is shared in memory. For children that write, give each its own git worktree.

**What is the difference between a subagent and a handoff?** A subagent reports back and the parent stays in
charge. In a handoff, the second agent takes over the conversation.

## Recall check
1. What is the main benefit of a subagent?
2. What does the child know at the start?
3. Why copy the config?
4. Which two things make the "read-only" promise true?

<details><summary>Answers</summary>

1. The exploration stays out of the parent's context.
2. The normal system prompt and its goal.
3. To change `max_turns` and `allowed_tools` without touching the parent's config.
4. `invoke` checks `allowed_tools`, and approval questions reach you.
</details>

**Sources:** [Anthropic, How we built our multi-agent research system](https://www.anthropic.com/engineering/multi-agent-research-system)
