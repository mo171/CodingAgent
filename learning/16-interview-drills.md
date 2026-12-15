# 16 · Interview drills

Cover the answer, say yours aloud, then check. Four skills: **locate, predict, build, defend.**

---

## A. Locate: answer in five seconds

| # | Question | Answer |
|---|---|---|
| 1 | Where is the agent loop? | [`agent/agent.py:37`](../agent/agent.py#L37) |
| 2 | Where does it decide to stop? | [`agent/agent.py:104`](../agent/agent.py#L104) |
| 3 | Where is the HTTP request sent? | [`client/llm_client.py:114`](../client/llm_client.py#L114) |
| 4 | Where are tool fragments collected? | [`client/llm_client.py:144`](../client/llm_client.py#L144) |
| 5 | Where is the retry delay? | [`client/llm_client.py:84`](../client/llm_client.py#L84) |
| 6 | Where does JSON text become a dictionary? | [`client/response.py:81`](../client/response.py#L81) |
| 7 | Where is the final message list built? | [`context/manager.py:96`](../context/manager.py#L96) |
| 8 | Where is the 80% threshold? | [`context/manager.py:116`](../context/manager.py#L116) |
| 9 | Where are old tool results cleared? | [`context/manager.py:174`](../context/manager.py#L174) |
| 10 | Where is the summary template? | [`prompts/system.py:290`](../prompts/system.py#L290) |
| 11 | Where is the order of prompt sections? | [`prompts/system.py:7`](../prompts/system.py#L7) |
| 12 | Where is a tool's schema generated? | [`tools/base.py:163`](../tools/base.py#L163) |
| 13 | Where do validation, hooks and approval happen? | [`tools/registry.py:68`](../tools/registry.py#L68) |
| 14 | Where is the list of built-in tools? | [`tools/builtin/__init__.py:28`](../tools/builtin/__init__.py#L28) |
| 15 | Where are custom tools loaded? | [`tools/discovery.py:45`](../tools/discovery.py#L45) |
| 16 | Where does a subagent start? | [`tools/subagents.py:78`](../tools/subagents.py#L78) |
| 17 | Where are MCP tools renamed? | [`tools/mcp/mcp_manager.py:58`](../tools/mcp/mcp_manager.py#L58) |
| 18 | Where is the MCP transport chosen? | [`tools/mcp/client.py:46`](../tools/mcp/client.py#L46) |
| 19 | Where is "approved or not" decided? | [`safety/approval.py:129`](../safety/approval.py#L129) |
| 20 | Where is the person asked? | [`ui/tui.py:556`](../ui/tui.py#L556) |
| 21 | Where are secrets removed for the shell? | [`tools/builtin/shell.py:143`](../tools/builtin/shell.py#L143) |
| 22 | Where are hooks run? | [`hooks/hook_system.py:38`](../hooks/hook_system.py#L38) |
| 23 | Where are the TOML files merged? | [`config/loader.py:75`](../config/loader.py#L75) |
| 24 | Where is the data folder chosen? | [`config/loader.py:21`](../config/loader.py#L21) |
| 25 | Where is memory read at start? | [`agent/session.py:53`](../agent/session.py#L53) |
| 26 | Where is memory written? | [`tools/builtin/memory.py:39`](../tools/builtin/memory.py#L39) |
| 27 | Where is a session saved to disk? | [`agent/persistence.py:53`](../agent/persistence.py#L53) |
| 28 | Where are slash commands handled? | [`main.py:125`](../main.py#L125) |
| 29 | Where do events become screen output? | [`main.py:83`](../main.py#L83) |
| 30 | Where is repetition detected? | [`context/loop_detector.py:27`](../context/loop_detector.py#L27) |

---

## B. Predict: what changes if…

| Change | Result |
|---|---|
| `tool_choice` becomes `"required"` | The model must call a tool every turn, so it never finishes. It runs until `max_turns` |
| `max_turns = 1` | One model call and its tools, then "Maximum turns reached". It can never use a tool and then answer |
| The `_agentic_loop` line that adds tool results is removed | The next call fails: requested tools have no answers |
| `PRUNE_MINIMUM_TOKENS = 0` | Pruning happens on almost every turn. The provider's cache is broken again and again, so cost goes up |
| `context_window` stays at 256,000 for a 32,000 model | It never summarises in time, and the API rejects the request |
| A custom tool is named `grep` | It replaces the built-in one, with a warning in the log |
| A tool's `description` becomes `"does stuff"` | The code works. The model stops choosing it, or misuses it |
| `is_mutating` returns `False` for `write_file` | `get_confirmation` is overridden there and still describes the action, but `check_approval` sees "not mutating" and approves everything |
| `hooks_enabled` is left out of the TOML | No hook runs, whatever `[[hooks]]` says |
| `self._messages.append` becomes `insert(0, …)` | The order is wrong and the API rejects it |
| `execute` is left out of a new tool | `TypeError` at start-up: abstract class |
| The same, but in `.ai-agent/tools/` | Nothing visible. The tool is silently missing |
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
This exact file was run against your current code and passes.

**Say:** *"The model is the only unpredictable part, so I replace it with a script. Then the loop is
ordinary code that I can test."* Next, write a test that sends arguments in two fragments. It fails, and
that is B2.

### Exercise 2 (10 min) · Fix B2 with a failing test first
Write the fragment test, watch it fail, dedent, watch it pass.

### Exercise 3 (15 min) · Add a tool
`file_info`, from [06](06-tools.md). Recite the checklist as you type.

### Exercise 4 (10 min) · Add a subagent
`test_writer`, from [09](09-subagents.md).

### Exercise 5 (20 min) · Close the safety hole
B4, B5 and B6, from [13](13-safety-and-approval.md). Show the before and after with `python -c "print(1)"`.

### Exercise 6 (25 min) · Run read-only tools in parallel
From [05](05-agent-and-react-loop.md). Expect: *"Why not all tools?"*

### Exercise 7 (25 min) · Let hooks block tools
From [11](11-hooks.md). Expect: *"Fail open or fail closed?"*

### Exercise 8 (20 min) · A sliding window
From [07](07-context-engineering.md). Expect: *"Why must it start at a user message?"*

### Exercise 9 (10 min) · `/checkpoints`
From [08](08-memory.md).

---

## D. Defend: the questions behind the questions

**Why no framework, such as LangChain?**
"To learn what they hide. The loop is about 130 lines. For production I'd compare: a framework gives
integrations, and costs control and easy debugging."

**What was the hardest bug?**
"Tool calls worked on one provider and failed on another. The second one streams arguments in fragments,
and my accumulator kept only the first because of an indentation mistake. I reproduced it with a scripted
stream, then fixed it with one dedent." Only tell this story after you have done it yourself.

**How do you know it works?**
Be honest: "There is no test suite yet. I check behaviour with a scripted model, and the next step is an
evaluation set that measures success rate, turns and cost."

**How would it scale to many users?**
"The loop waits most of the time, so one process can serve many sessions. Each already has its own
`Session`. I'd move sessions to a database, run tools in a sandbox per user, limit spending, and send events
over websockets."

**What would you change if you began again?**
"Typed events in place of dictionaries. One approval function that fails closed. Tests from the first day.
And a shared helper for `/save` and `/resume`, which are copied today."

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
5. The history passes 80%.
6. You say "remember that I use pnpm", quit, and come back tomorrow.
7. You type `/resume <id>`.

Check yourself against [14](14-orchestration.md). When you can do all seven without notes, you are ready.
