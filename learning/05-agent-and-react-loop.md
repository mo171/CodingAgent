# 05 · The agent and its ReAct loop

**You will learn:** what makes a program an agent, the ReAct pattern, and every line of
`agent/agent.py`.

---

## Part 1: The idea

### Chatbot, workflow, agent

| | Who decides the next step | Example |
|---|---|---|
| Chatbot | nobody: one question, one answer | A FAQ bot |
| Workflow | your code: fixed steps | Translate, then check, then format |
| **Agent** | **the model**, inside a loop you control | This repo |

An agent is a model using tools in a loop, choosing its own next step from what it just saw.

### ReAct = Reasoning + Acting
From a 2022 paper by Yao and others. Before it, a model either reasoned in text (and could invent
facts) or took actions (with no plan). ReAct **interleaves** them:

```
Thought      I need to see how config is loaded.
Action       read_file(path="config/loader.py")
Observation  1|from pathlib import Path ...
Thought      It merges two TOML files. Now I can answer.
Answer       ...
```
Each observation is real information, so it corrects the next thought.

In the original, "Action:" was plain text that the program had to parse. Today, models have native
tool calling, so actions are structured data. The pattern is the same.

### Is the loop cyclic or acyclic?
People mix these up, so be exact:
- The **control flow is cyclic**: model, tools, model, tools, until done. The number of rounds is not
  known in advance.
- A fixed **workflow** is usually *acyclic*, a DAG (directed acyclic graph): steps flow forward and
  never return.
- The **history only grows forward**. Each round adds messages to the end.

So: *"It's a cyclic loop over an append-only history."* Cycles need a way out, and this repo has three.

### Ways an agent loop must be able to stop

| Reason | In this repo |
|---|---|
| The model is finished | No tool calls in the reply ([`agent/agent.py:117`](../agent/agent.py#L117)) |
| Too many rounds | `max_turns`, default 100 ([`agent/agent.py:42`](../agent/agent.py#L42) and [`agent/agent.py:178`](../agent/agent.py#L178)) |
| Going in circles | The loop detector. It **nudges** the model, it does not stop it ([`agent/agent.py:168`](../agent/agent.py#L168)) |
| The person says stop | Ctrl+C cancels the request: `_handle_ctrl_c` in `main.py`. At an empty prompt it only prints a hint, [`main.py:75`](../main.py#L75) |
| Too much money or time | Not implemented for the main agent. Subagents have a time limit |

---

## Part 2: The `Agent` class

### Construction
[`agent/agent.py:13-20`](../agent/agent.py#L13-L20). It takes a `Config` and a `confirmation_callback`, and builds a `Session`.

The **callback** is a key design choice. The agent needs a human's yes or no, but it must not know
about terminals. So the CLI passes in a function ([`main.py:54`](../main.py#L54)). A web app would pass a different
one. This is **dependency injection**.

### `run()`: the wrapper
[`agent/agent.py:22-37`](../agent/agent.py#L22-L37): before-hook, start event, add the user message, run the loop while passing
every event upward, after-hook, end event.

Before adding your message, it calls `close_open_tool_calls` ([`context/manager.py:103`](../context/manager.py#L103)). If you pressed Ctrl+C
while a tool was running, the history holds a request without an answer, which the API rejects. This adds
the answer *"Tool call was interrupted"*, so the conversation can go on.

It also watches the stream for `TEXT_COMPLETE` to remember the final answer ([`agent/agent.py:33`](../agent/agent.py#L33)). If
the model speaks several times, the **last** text wins.

---

## Part 3: The loop, phase by phase

[`agent/agent.py:39-178`](../agent/agent.py#L39-L178). One pass of the `for` is one **turn**: one model call plus the tools it asked
for.

```
 ┌──▶ A. make room      too full? summarise
 │    B. THINK          send history + tool schemas, stream the reply
 │    C. remember       save the assistant message
 │    D. finished?      no tool calls → return
 │    E. ACT            run each tool
 │    F. OBSERVE        save the results
 │    G. look after     loop check, usage, prune
 └────┘
```

### A. Make room ([`agent/agent.py:47-54`](../agent/agent.py#L47-L54))
If the last reported usage passed 80% of the window, summarise first. Details in
[07](07-context-engineering.md).

### B. Think ([`agent/agent.py:56-89`](../agent/agent.py#L56-L89))
Schemas are fetched **every turn**, so a tool added mid-session would be picked up. Four events matter:

| Event | Action |
|---|---|
| `TEXT_DELTA` | add to `response_text` **and** yield to the screen |
| `TOOL_CALL_COMPLETE` | add to `tool_calls` |
| `ERROR` | keep any text already shown, run `on_error` hooks, yield an `AGENT_ERROR`, and **return** |
| `MESSAGE_COMPLETE` | keep the usage |

Text and tool calls can arrive **in the same reply**: "Let me check that file" plus a `read_file`.

### C. Remember what the model said ([`agent/agent.py:91`](../agent/agent.py#L91))
The assistant message is saved with its tool requests, **before** the tools run. The API insists that
a `tool` message follows the assistant message that asked for it.

One detail matters a lot: [`agent/agent.py:101`](../agent/agent.py#L101) uses `json.dumps(tc.arguments)`. It used to be `str(...)`, which writes
Python text and not JSON:
```
{'path': 'a.txt'}      str()         ✗ single quotes: not JSON
{"path": "a.txt"}      json.dumps()  ✓
```
Strict providers could reject the request. Others accepted it and quietly showed the model malformed examples
of its own calls (B3).

A completely empty reply is not stored, because the API would reject it in the next request.

### D. Finished? ([`agent/agent.py:117-123`](../agent/agent.py#L117-L123))
No tool calls: record usage, prune, `return`. **The absence of an action is the stop signal.** There is
no "done" tool.

### E. Act ([`agent/agent.py:127-160`](../agent/agent.py#L127-L160))
For each call: yield start, record it for the loop detector, `invoke`, yield complete, keep the result.

- Tools run **one after another**, even when independent. Measured: two 0.3 second reads took 0.6
  seconds. The system prompt encourages parallel calls ([`prompts/system.py:156`](../prompts/system.py#L156)), and the model can
  ask for several at once, but the harness runs them in sequence. Recipe in Part 5.
- `invoke` never raises. A failed tool gives a `ToolResult` with `success=False`.

### F. Observe ([`agent/agent.py:162-166`](../agent/agent.py#L162-L166))
Results join the history as `tool` messages, each linked by its call id. The next turn's model call
includes them. **This is the only way a tool's output reaches the model.**

### G. Look after the loop ([`agent/agent.py:168-177`](../agent/agent.py#L168-L177))
1. **Loop check.** If the detector complains, a *user* message is added telling the model to change
   approach.
2. **Usage** is added to the totals.
3. **Prune** old tool output.

### After the loop ([`agent/agent.py:178`](../agent/agent.py#L178))
This line is reached only if `max_turns` ran out. Every normal finish used `return`.

---

## Part 4: The loop detector

`context/loop_detector.py`. Every action becomes one line of text, such as
`tool_call|read_file|path=a.txt`. Argument names are sorted ([`context/loop_detector.py:19`](../context/loop_detector.py#L19)) so the
same call always gives the same text. The last 20 are kept.

| Check | Rule |
|---|---|
| Exact repeat ([`context/loop_detector.py:31-34`](../context/loop_detector.py#L31-L34)) | The last 3 actions are identical |
| Cycle ([`context/loop_detector.py:36-44`](../context/loop_detector.py#L36-L44)) | The last 4 are A,B,A,B, or the last 6 are A,B,C,A,B,C |

The cycle check only starts once **six** actions are recorded, so A,B,A,B alone is not reported. Verified.

Measured: with four identical calls, the warning appeared after the 3rd **and again after the 4th**,
because the history is not cleared after warning.

**Know its limits.** Text replies are recorded as well ([`agent/agent.py:112`](../agent/agent.py#L112)). If the model says
something slightly different before each identical call, the lines alternate and neither rule fires.
And it compares text exactly, so `limit=100` then `limit=101` looks like progress.

**Why warn rather than stop?** The model may have a good reason, such as polling. `max_turns` is the
hard limit behind it.

---

## Part 5: Change it yourself

### Run read-only tools in parallel (tested)
In `agent/agent.py`, add `import asyncio`, and put this before the `for tool_call in tool_calls:` loop:
```python
if len(tool_calls) > 1 and all(self._is_read_only(tc) for tc in tool_calls):
    for tc in tool_calls:
        yield AgentEvent.tool_call_start(tc.call_id, tc.name, tc.arguments)
        self.session.loop_detector.record_action(
            "tool_call", tool_name=tc.name, args=tc.arguments
        )
    results = await asyncio.gather(*(self._invoke(tc) for tc in tool_calls))
    for tc, result in zip(tool_calls, results):
        yield AgentEvent.tool_call_complete(tc.call_id, tc.name, result)
        tool_call_results.append(
            ToolResultMessage(tc.call_id, result.to_model_output(), not result.success)
        )
    tool_calls = []          # nothing left for the one-by-one loop below
```
And two small methods:
```python
def _is_read_only(self, tc: ToolCall) -> bool:
    tool = self.session.tool_registry.get(tc.name)
    return tool is not None and not tool.is_mutating(tc.arguments)

async def _invoke(self, tc: ToolCall):
    return await self.session.tool_registry.invoke(
        tc.name, tc.arguments, self.config.cwd,
        self.session.hook_system, self.session.approval_manager,
    )
```
Result when tested: both reads started together and finished in 0.3 seconds, not 0.6.

**Why only read-only tools?** Two edits to the same file at once could overwrite each other, and two
approval questions cannot share one keyboard. `gather` returns results in the order you asked, not the
order they finished, so ids always match.

### Show token usage after each answer (tested)
The event already has a place for it. At [`agent/agent.py:37`](../agent/agent.py#L37):
```python
yield AgentEvent.agent_end(final_response, self.session.context_manager.total_usage)
```
Then handle `AGENT_END` in `main.py`:
```python
elif event.type == AgentEventType.AGENT_END:
    usage = event.data.get("usage")
    if usage:
        console.print(f"[muted]session tokens: {usage['prompt_tokens']} in, "
                      f"{usage['completion_tokens']} out, {usage['cached_tokens']} cached[/muted]")
```

### Other changes

| I want to… | Do this |
|---|---|
| Change the turn limit | `max_turns` in `config.toml` |
| Stop on a loop instead of warning | At [`agent/agent.py:169`](../agent/agent.py#L169): yield an `agent_error` and `return` |
| Add a spending limit | After `add_usage`, compare `total_usage.total_tokens` with a limit; yield an error and return |

---

## Part 6: Known limits

| Limit | Effect |
|---|---|
| No overall time limit on the main loop | A slow tool or model can keep you waiting. Ctrl+C works |
| Tools run one after another | Slower than necessary. Recipe in Part 5 |
| No spending limit | `max_turns` is the only brake |

## Part 7: Interview questions

**How does the agent know it is finished?** The reply has no tool calls. The model's silence about
actions is the signal.

**What if the model asks for a tool that does not exist?** The registry returns an error result naming
it, and the model can recover. The UI shows a neutral panel, because an unknown tool has no kind.

**Why save the assistant message before running tools?** The API needs the order: request, then result.

**Why are results stored after all the tools finish, not one by one?** Either works. Grouping keeps
the assistant message and its results together. The danger is stopping in between, which leaves a
request with no answer. `close_open_tool_calls` repairs that.

**ReAct or plan-and-execute?** ReAct decides one step at a time, so it adapts well but can wander.
Plan-and-execute makes a plan first, which is steadier but less flexible. This repo is ReAct with a
`todos` tool, which gives the model a place to keep a plan.

## Recall check
1. Name the seven phases of a turn.
2. Why is `json.dumps` needed at [`agent/agent.py:101`](../agent/agent.py#L101)?
3. What are the two loop rules?
4. When is line 165 reached?

<details><summary>Answers</summary>

1. Make room, think, remember, finished?, act, observe, look after.
2. The API expects JSON text. `str()` of a dictionary uses single quotes.
3. Three identical actions in a row, or a cycle of length 2 or 3 repeated twice.
4. Only when `max_turns` runs out.
</details>

**Sources:** [ReAct paper](https://arxiv.org/abs/2210.03629) ·
[Anthropic, Building effective agents](https://www.anthropic.com/research/building-effective-agents)
