# 16 · Interview drills

Cover the answer, say yours aloud, then check. Four skills: **locate, predict, build, defend.**

---

## A. Locate: answer in five seconds

| # | Question | Answer |
|---|---|---|
| 1 | Where is the agent loop? | `Run._work` in [`agent/run.py`](../agent/run.py) |
| 2 | Where does it decide to stop? | `next_step` in [`agent/run.py`](../agent/run.py) |
| 3 | Where is the HTTP request sent? | [`client/llm_client.py:200`](../client/llm_client.py#L200) |
| 4 | Where are tool fragments collected? | [`client/llm_client.py:226`](../client/llm_client.py#L226) |
| 5 | Where is the retry delay? | [`client/llm_client.py:146`](../client/llm_client.py#L146) |
| 6 | Where does JSON text become a dictionary? | [`client/response.py:85`](../client/response.py#L85) |
| 7 | Where is the final message list built? | [`context/conversation.py`](../context/conversation.py) |
| 8 | Where is it decided that a request is too long? | [`context/conversation.py`](../context/conversation.py) |
| 9 | Where are old tool results cleared? | [`context/conversation.py`](../context/conversation.py) |
| 10 | Where is the summary template? | [`prompts/system.py:301`](../prompts/system.py#L301) |
| 11 | Where is the order of prompt sections? | [`prompts/system.py:7`](../prompts/system.py#L7) |
| 12 | Where is a tool's schema generated? | [`tools/base.py:176`](../tools/base.py#L176) |
| 13 | Where do validation, hooks and approval happen? | [`tools/registry.py:64`](../tools/registry.py#L64) |
| 14 | Where is the list of built-in tools? | [`tools/builtin/__init__.py:30`](../tools/builtin/__init__.py#L30) |
| 15 | Where are custom tools loaded? | [`tools/discovery.py:48`](../tools/discovery.py#L48) |
| 16 | Where does a subagent start? | [`tools/subagents.py:111`](../tools/subagents.py#L111) |
| 17 | Where are MCP tools renamed? | [`tools/mcp/mcp_manager.py:71`](../tools/mcp/mcp_manager.py#L71) |
| 18 | Where is the MCP transport chosen? | [`tools/mcp/client.py:50`](../tools/mcp/client.py#L50) |
| 19 | Where is "approved or not" decided? | [`safety/approval.py:153`](../safety/approval.py#L153) |
| 20 | Where is the person asked? | [`ui/tui.py:557`](../ui/tui.py#L557) |
| 21 | Where are secrets removed for the shell? | [`tools/builtin/shell.py:165`](../tools/builtin/shell.py#L165) |
| 22 | Where are hooks run? | [`hooks/hook_system.py:50`](../hooks/hook_system.py#L50) |
| 23 | Where are the TOML files merged? | [`config/loader.py:75`](../config/loader.py#L75) |
| 24 | Where is the data folder chosen? | [`config/loader.py:22`](../config/loader.py#L22) |
| 25 | Where is memory read at start? | [`agent/session.py:52`](../agent/session.py#L52) |
| 26 | Where is memory written? | [`tools/builtin/memory.py:56`](../tools/builtin/memory.py#L56) |
| 27 | Where is a session saved to disk? | [`agent/persistence.py:58`](../agent/persistence.py#L58) |
| 28 | Where are slash commands handled? | [`main.py:216`](../main.py#L216) |
| 29 | Where do events become screen output? | [`main.py:171`](../main.py#L171) |
| 30 | Where is repetition detected? | [`agent/progress.py`](../agent/progress.py) |

---

## B. Predict: what changes if…

| Change | Result |
|---|---|
| `tool_choice` becomes `"required"` | The model must call a tool every turn, so it never finishes. It runs until `max_turns` |
| `max_turns = 1` | One model call and its tools, then "Maximum turns reached". It can never use a tool and then answer |
| The `_run_tools` line that adds tool results is removed | The next call fails: requested tools have no answers |
| `PRUNE_MINIMUM_TOKENS = 0` | Pruning happens on almost every turn. The provider's cache is broken again and again, so cost goes up |
| `context_window` stays at 256,000 for a 32,000 model | It never summarises in time, and the API rejects the request |
| A custom tool is named `grep` | It replaces the built-in one, with a warning in the log |
| A tool's `description` becomes `"does stuff"` | The code works. The model stops choosing it, or misuses it |
| `is_mutating` returns `False` for `write_file` | `get_confirmation` is overridden there and still describes the action, but `check_approval` sees "not mutating" and approves everything |
| `hooks_enabled` is left out of the TOML | No hook runs, whatever `[[hooks]]` says |
| `self._messages.append` becomes `insert(0, …)` | The order is wrong and the API rejects it |
| `execute` is left out of a new tool | `TypeError` at start-up: abstract class |
| The same, but in `.ai-agent/tools/` | A warning at start-up, and the tool is missing |
| `markup=False` is removed in the UI | Text such as `[bold]` from the model is treated as styling |
| `return_exceptions=True` is removed | One broken MCP server stops the program from starting |
| The lazy import in `tools/subagents.py` moves to the top | Circular import: the program does not start |

---

## C. Build: live exercises

Say your plan first, code second, test third.

### Exercise 1 (15 min) · Test the agent without an API ⭐
Nothing impresses more in this field than testing an agent with a scripted model.
```python
# tests/test_agent.py     run: python -m unittest tests.test_agent
import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

os.environ.setdefault("API_KEY", "fake")

from agent.agent import Agent
from config.config import Config


def text(content):
    return NS(usage=None, choices=[NS(finish_reason=None, delta=NS(content=content, tool_calls=None))])


def call(name, args):
    fn = NS(name=name, arguments=args)
    tool_call = NS(index=0, id="c1", function=fn)
    return NS(usage=None, choices=[NS(finish_reason=None, delta=NS(content=None, tool_calls=[tool_call]))])


class FakeModel:
    """Returns one scripted reply per request."""
    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []
        self.chat = NS(completions=self)

    async def create(self, **kwargs):
        self.requests.append(kwargs)
        reply = self.replies.pop(0)

        async def stream():
            for chunk in reply:
                yield chunk
        return stream()

    async def close(self):
        pass


class AgentTests(unittest.TestCase):
    def test_reads_a_file_then_answers(self):
        async def scenario():
            cwd = Path(tempfile.mkdtemp())
            (cwd / "a.txt").write_text("hello", encoding="utf-8")
            model = FakeModel([[call("read_file", '{"path": "a.txt"}')], [text("It says hello")]])
            async with Agent(Config(cwd=cwd, data_dir=cwd / "data")) as agent:
                agent.session.client._client = model
                events = [event async for event in agent.run("what is in a.txt?")]
            return events, model.requests

        events, requests = asyncio.run(scenario())
        self.assertEqual(events[-1].data["response"], "It says hello")
        self.assertEqual([m["role"] for m in requests[1]["messages"]], ["system", "user", "assistant", "tool"])
        self.assertIn("hello", requests[1]["messages"][-1]["content"])
```
The repo now contains a fuller version of this idea: `tests/helpers.py` and 220 tests. Still, learn to write this
small one from memory.

**Say:** *"The model is the only unpredictable part, so I replace it with a script. Then the loop is
ordinary code that I can test."*

### Exercise 2 (10 min) · Break it, then fix it
Indent the block at [`client/llm_client.py:249`](../client/llm_client.py#L249) one level too far, which brings back B2. Run `python -m unittest` and
see which tests fail. Explain why, then undo it. Do the same with `json.dumps` in `agent/agent.py`.

### Exercise 3 (15 min) · Add a tool
`file_info`, from [06](06-tools.md). Recite the checklist as you type.

### Exercise 4 (10 min) · Add a subagent
`test_writer`, from [09](09-subagents.md).

### Exercise 5 (20 min) · Ask before MCP tools
From [13](13-safety-and-approval.md). Write the test first. Expect: *"Will this annoy people?"*

### Exercise 6 (25 min) · Run read-only tools in parallel
From [05](05-agent-and-react-loop.md). Expect: *"Why not all tools?"*

### Exercise 7 (25 min) · Let hooks block tools
From [11](11-hooks.md). Expect: *"Fail open or fail closed?"*

### Exercise 8 (20 min) · A sliding window
From [07](07-context-engineering.md). Expect: *"Why must it start at a user message?"*

### Exercise 9 (15 min) · Save automatically
From [08](08-memory.md): save the session after every answer. Expect: *"What if two windows are open?"*

---

## D. Defend: the questions behind the questions

**Why no framework, such as LangChain?**
"To learn what they hide. The loop is about 140 lines. For production I'd compare: a framework gives
integrations, and costs control and easy debugging."

**What was the hardest bug?**
"Tool calls worked on one provider and failed on another. The second one streams arguments in fragments,
and the accumulator kept only the first because of an indentation mistake. We reproduced it with a scripted
stream, then fixed it." Before you tell this story, do Exercise 2, so that you can answer every follow-up question.

**How do you know it works?**
"There are 220 tests with a scripted model, so they need no network. The first 92 were also run against the old
code, where more than 50 failed, so they really detect the bugs. Search is scored separately, on real
commits. For success rate and cost there are 12 real tasks with hidden checks (`evals/run_tasks.py`). Give the numbers
only after you ran them with a real model."

**How would it scale to many users?**
"The loop waits most of the time, so one process can serve many sessions. Each already has its own
`Session`. I'd move sessions to a database, run tools in a sandbox per user, limit spending, and send events
over websockets."

**What would you change if you began again?**
"Typed events in place of dictionaries. A safety layer that fails closed from the first day. And tests from the
first day: most of the bugs we fixed would have been found within minutes."

**How do you reduce cost?**
"Keep the start of the request unchanged so caching works. Limit tool output. Prune in bulk. Use a smaller
model for subagents. Stop loops early."

**How do you make it more accurate?**
"Better tool descriptions and error messages first, because they are cheap. Then verification: let it run
the tests. Then better context. A bigger model last."

**When should you not build an agent?**
"When the steps are known in advance. A fixed workflow is cheaper, faster and easier to test."

---

## E. Trace it aloud

Do each in two minutes, naming files:
1. You type a question and the answer appears.
2. The model calls `edit` and the text is not unique.
3. The model calls an MCP tool.
4. The model delegates to `code_reviewer`.
5. The next request would not fit.
6. You say "remember that I use pnpm", quit, and come back tomorrow.
7. You type `/resume <id>`.

Check yourself against [14](14-orchestration.md). When you can do all seven without notes, you are ready.
