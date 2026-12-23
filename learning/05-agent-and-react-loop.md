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

### `run()`: a thin door
`Agent.run` creates a `Run` for each message and passes its events on. The work is in [`agent/run.py`](../agent/run.py).

---

## Part 3: The run

[`agent/run.py`](../agent/run.py). A **run** works on one message until there is an **outcome**. One pass of its `for` is one
**turn**: one model call plus the tools it asked for.

```
 ┌──▶ make room       too full? summarise
 │    ask             send history + tool schemas, stream the reply     → Turn
 │    remember        save the assistant message and the usage
 │    next_step()     THE decision
 │       ├─ RunTools   run them, save each result at once ─────────┐
 │       ├─ AskAgain   wait, or add a note ────────────────────────┤
 │       └─ Finish     the outcome → end                           │
 └─────────────────────────────────────────────────────────────────┘
```

### Why one place decides
Before, the loop ended wherever a `return` stood, and "no tool calls" meant "done". So a reply that was cut off in
the middle of a sentence counted as an answer, and so did an empty one. Now:

1. The client gives every way to stop a name: `Stop`, in [`client/stop.py`](../client/stop.py).
2. `next_step(turn, limits)` turns it into a step. It does no I/O, so a test can check **every** combination.
3. `Run.go` has one exit, and `agent_end` always carries an `Outcome`.

| `Stop` | Meaning | Step |
|---|---|---|
| `TOOL_CALLS` | It asked for tools | Run them |
| `DONE` | An answer | Look at the evidence (Part 4b). Then completed, or ask for the proof |
| `CUT_OFF` | The output limit, or a stream that broke off | "Continue exactly where it stopped", 3 times at most. The parts are joined |
| `EMPTY` | No text, no calls | Ask again, twice at most |
| `RETRYABLE` | 429, 5xx, a lost connection, an error inside the stream | Wait and try again, 3 times, but only if nothing was shown yet |
| `FILTERED`, `OVERFLOW`, `AUTH`, `FAILED` | The same request would fail again | Failed, with the reason |

An unknown finish reason is `FAILED`, never `DONE`: *a forgotten case must be loud*.

### Why it always ends
Every recovery uses up a counter in `Limits`. Only progress refills them: a tool that succeeded with a new result.
Behind that stands `max_turns`, which counts every request.

### The outcome
`completed`, `stopped` (a limit, or no progress), `failed` or `cancelled`, in [`agent/outcome.py`](../agent/outcome.py). Everybody who wants
to know whether it worked reads this and not the text: the exit code of the program, the parent of a subagent, the
`after_agent` hook, the trace.

### Details that matter
- **Results are saved one by one**, right after each tool. If you press Ctrl+C during the second tool, the model still
  knows what the first one did. `close_open_tool_calls` answers only those that never finished.
- **Arguments go back as JSON** (`json.dumps`). It used to be `str(...)`, which writes Python text with single quotes (B3).
- **An empty reply is not stored**, because the API would reject it in the next request. Nor are calls that will never run.
- `invoke` never raises. A failed tool gives a `ToolResult` with `success=False`.
- Tools run **one after another**, even when independent.

---

## Part 4: Going in circles

[`agent/progress.py`](../agent/progress.py) looks at what the tools **did**, never at what the model says. A step is the call *and* its result.

| Rule | Effect |
|---|---|
| The same call with the same result, 3 times | A warning below the result |
| 5 times | Stopped |
| 6 turns in which every tool failed | Stopped |
| Something new succeeded | All counting starts again |

Because the result counts, asking *"is the build ready?"* twenty times is fine as long as the answer changes. Because
only success with something new resets the count, *test, edit, test, edit* is no circle, but A, B, A, B is.

The old version compared the last lines of a list in which the model's own words stood too. One different sentence
before each call hid every repetition.

---

## Part 4b: Proof before "done"

A model says "fixed and verified" easily. [`agent/evidence.py`](../agent/evidence.py) does not take its word. The workspace writes down **facts**
in the order they happened: these files changed, this command ran and ended with this exit code. When the model wants to
finish, `Evidence` reads them:

| Facts of this run | What happens |
|---|---|
| No code changed. Documentation and settings do not count | Finish. A question is never slowed down |
| A check passed after the last change | Finish, `verified = True` |
| Code changed, no check since | Ask once, and name the checks of the project |
| A check failed and has not passed since, or a file does not parse | Ask, twice at most |
| Still no proof | Finish, `verified = False`, and you see "Not verified: …" |

**What is a check?** ([`workspace/checks.py`](../workspace/checks.py)) Any command that could fail because of the code: tests, a build, a linter, the
program itself. `git status`, `cat` or `pip install` work just as well with broken code, so they prove nothing.

**Three traps:**
- `pytest | tail` ends with the exit code of `tail`. The model is told to run the check alone.
- After a failed `pytest`, a successful `python -c "print(1)"` proves nothing. The *same* check has to pass.
- `pytest` that is not installed has not failed. It never ran.

**The limit:** a check proves only what it tests, and a model can run one that tests nothing. How often that happens is
a question for the evals.

Open to-dos are shown once more at the same moment.

---

## Part 5: Change it yourself

| I want to… | Do this |
|---|---|
| Change the turn limit | `max_turns` in `config.toml` |
| Allow more or fewer repairs | `Limits.ALLOWED` in `agent/run.py` |
| Handle a new way to stop | A name in `Stop`, a `case` in `next_step`. The test of all combinations fails until both exist |
| Add a spending limit | In `Run._work`, compare `history.total_usage.total_tokens` with a limit and set a `STOPPED` outcome |
| Show token usage after each answer | Handle `AGENT_END` in `main.py` and read `session.conversation.total_usage` |

---

## Part 6: Known limits

| Limit | Effect |
|---|---|
| No overall time limit on the main loop | A slow tool or model can keep you waiting. Ctrl+C works |
| Tools run one after another | Slower than necessary |
| No spending limit | `max_turns` is the only brake |

## Part 7: Interview questions

**How does the agent know it is finished?** The reply has text, no tool calls, and the provider says it is complete.
Without the third part, a reply that was cut off would count as an answer.

**What if the model asks for a tool that does not exist?** The registry returns an error result naming
it, and the model can recover. The UI shows a neutral panel, because an unknown tool has no kind.

**Why save the assistant message before running tools?** The API needs the order: request, then result.

**Why are results stored one by one?** Stopping in between must not lose what was already done. They used to be stored
together at the end. After Ctrl+C the model then read that a file was never written, although it was.

**ReAct or plan-and-execute?** ReAct decides one step at a time, so it adapts well but can wander.
Plan-and-execute makes a plan first, which is steadier but less flexible. This repo is ReAct with a
`todos` tool, which gives the model a place to keep a plan.

## Recall check
1. Which three steps can `next_step` return?
2. Why does an unknown finish reason not count as done?
3. When is the same call no repetition?
4. What makes sure that a run ends?

<details><summary>Answers</summary>

1. `RunTools`, `AskAgain`, `Finish`.
2. Nobody would notice that something is missing. An error is noticed at once.
3. When its result is different.
4. Counters that only progress refills, and `max_turns` behind them.
</details>
