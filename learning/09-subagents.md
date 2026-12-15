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
| Two definitions | [`tools/subagents.py:120-141`](../tools/subagents.py#L120-L141) | The specialists |

**Definition and runner are separate.** A new specialist is data, not code.

### The two specialists

| | `codebase_investigator` | `code_reviewer` |
|---|---|---|
| Tools | `read_file`, `grep`, `glob`, `list_dir` | `read_file`, `grep`, `list_dir` |
| Turns | 20 | 10 |
| Time | 600 s | 300 s |
| Job | Answer questions about the code | Find problems in code |

### `execute`, step by step ([`tools/subagents.py:43-117`](../tools/subagents.py#L43-L117))
1. **Import `Agent` here**, not at the top, to avoid a circular import.
2. **Copy the config:** `self.config.to_dict()`, then change `max_turns` and `allowed_tools`, then build a
   new `Config`. The parent's object is untouched.
3. **Write the prompt:** the specialist's instructions, then the goal, then rules such as "be concise".
   It is sent as the child's *user* message. The child's *system* prompt is the normal one.
4. **Run:** `async with Agent(subagent_config) as agent`, and read its events.
5. **Collect:** the names of tools used, and the latest text.
6. **Stop early** if the deadline passes or an error arrives.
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
| Saved user memory (read from disk) | The approval **callback** |
| MCP server settings | MCP **connections**: the child opens its own, which is slow |

### Can a subagent start a subagent?
Not in practice. Neither specialist has a subagent in its allowed tools. If you define one with
`allowed_tools=None`, it will see all of them, and could start more. Always set the list.

---

## Part 3: Weak points

1. **The safety gap (B7).** `allowed_tools` only hides tools from the child. If the child's model asks for
   `write_file` anyway, it runs. And the child has no approval callback, so questions are answered "yes"
   automatically. Verified: a "read-only" investigator overwrote a file, although the parent's user would
   have refused. A model rarely asks for tools it was not shown, but a malicious file could suggest it.
   **Fix both halves:** check `allowed_tools` inside `invoke`, and refuse when there is no callback.
2. **You see nothing while it runs.** The child's events are collected, not forwarded.
3. **Its tokens are not counted.** Verified: the parent's total covered only the parent's own two calls.
4. **The time limit is checked only when an event arrives** ([`tools/subagents.py:84`](../tools/subagents.py#L84)). A child stuck inside
   one slow call is not interrupted.
5. **They run one at a time**, because the loop runs tools in sequence, and `is_mutating` is always true.
6. **A cosmetic slip:** descriptions begin with `subagent_`, as in "subagent_Investigates the codebase…"
   ([`tools/subagents.py:36`](../tools/subagents.py#L36)). The model reads that (B32).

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
and add `TEST_WRITER` to the list at [`tools/subagents.py:144-148`](../tools/subagents.py#L144-L148). It appears as `subagent_test_writer`.

**Fix B7 before giving a subagent write or shell access.**

### Enforce the tool list (tested)
[`tools/registry.py:77`](../tools/registry.py#L77):
```python
allowed = self.config.allowed_tools
if tool is None or (allowed and name not in allowed):
```

### Other changes

| I want to… | How |
|---|---|
| Use a cheaper model for children | Add `model: str \| None` to the definition. In `execute`: `config_dict["model"]["name"] = …` |
| Count the child's tokens | Before the `async with` ends, read `agent.session.context_manager.total_usage` and put it in `metadata` |
| A strict time limit | Wrap the whole run in `asyncio.wait_for` |
| Avoid reconnecting MCP | `config_dict["mcp_servers"] = {}` |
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
3. Why copy the config through `to_dict()`?
4. Which two fixes make the "read-only" promise true?

<details><summary>Answers</summary>

1. The exploration stays out of the parent's context.
2. The normal system prompt and its goal.
3. To change `max_turns` and `allowed_tools` without touching the parent's config.
4. Check `allowed_tools` in `invoke`, and refuse when no callback exists.
</details>

**Sources:** [Anthropic, How we built our multi-agent research system](https://www.anthropic.com/engineering/multi-agent-research-system)
