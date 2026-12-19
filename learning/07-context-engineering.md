# 07 · Context engineering

**You will learn:** what context engineering is, the ways to control a context window, which of them
this repo uses, and the exact lines to change.

---

## Part 1: The idea

### The window is a budget
A model can only read a limited number of tokens per call: its **context window**. Everything shares it:
instructions, tool schemas, the conversation, tool results, and the answer itself. A token is about four
characters of English.

### A bigger window does not solve it
1. **Attention thins out.** Models find facts less reliably as the context fills. People call this
   *context rot*.
2. **The middle is weakest.** The "Lost in the Middle" study found that models use information at the
   beginning and end of a long input better than information in the middle.
3. **You pay for every token, every turn.** An agent re-sends the whole history on each model call.

So the goal is not "fit as much as possible". Anthropic's engineers describe it as finding *the smallest
set of high-signal tokens* that gets the result you want.

**Prompt engineering** asks: how do I word this? **Context engineering** asks: of everything I could
show, what should the model see *right now*?

### The five moves

| Move | Meaning | In this repo |
|---|---|---|
| **Write** | Keep it outside the window | `memory`, `todos`, saved sessions |
| **Select** | Bring in only what is needed | The model calls `grep` and `read_file` when it needs to |
| **Trim** | Remove what is stale | `prune_tool_outputs` |
| **Compress** | Replace with a summary | `ChatCompactor` |
| **Isolate** | Give a job its own window | Subagents |

You can place every technique you hear about in one of these five.

---

## Part 2: What is in the window

`get_messages` ([`context/manager.py:144-158`](../context/manager.py#L144-L158)) builds it: the system prompt, then every message in order.
Tool schemas travel beside it in the `tools` field and cost tokens too.

| Piece | Measured size | Changes? |
|---|---|---|
| System prompt | about 3,200 tokens | Fixed for the session |
| Tool schemas (13 tools, 2 subagents) | about 2,600 tokens | Fixed, unless tools are added |
| Conversation | grows | Added to every turn |

So about 5,800 tokens are used before you type anything.

### How the system prompt is assembled
`get_system_prompt` ([`prompts/system.py:7-39`](../prompts/system.py#L7-L39)), in this order:

| # | Section | Included | Why it is there |
|---|---|---|---|
| 1 | Identity | always | Role and attitude |
| 2 | Environment | always | Date, operating system, folder, shell. Stops wrong guesses such as `ls` on Windows |
| 3 | Tool guidelines | if there are tools | Which tool for which job |
| 4 | AGENTS.md rules | always | How project instructions work |
| 5 | Security | always | Secrets, prompt injection |
| 6 | Project instructions | if `AGENT.MD` exists | Your project's conventions |
| 7 | User instructions | if set | Personal preferences |
| 8 | Remembered context | if memory has entries | Long-term memory |
| 9 | Operational guidelines | always | Tone, workflow, coding rules. The longest part |

**Design points to mention:** every section is its own function, so it can be tested and reordered.
Optional ones cost nothing when absent. And text from outside is wrapped with a sentence saying where it
came from, such as "provided by the project maintainers", so the model knows how to weigh it.

**Project instructions:** the first of `AGENT.MD`, `AGENT.md` and `AGENTS.md` found in the working directory is used
([`config/loader.py:15`](../config/loader.py#L15)). The prompt also describes nested `AGENTS.md` files. The code does not load those by itself:
the model is told to look for them.

### What each message carries
`MessageItem` ([`context/manager.py:14-20`](../context/manager.py#L14-L20)) has fields the model gets (`role`, `content`, `tool_calls`,
`tool_call_id`) and fields only we use (`token_count`, `pruned_at`). `to_dict` sends the first group.

---

## Part 3: Is it a sliding window?

**No.** This is a question you were right to ask, and here is the precise answer.

| Strategy | How it works | Good | Bad |
|---|---|---|---|
| Sliding window | Keep only the last N messages or tokens | Simple, cheap | Forgets the original goal |
| Pruning | Blank out old tool results, keep the rest | Keeps the story | Details must be fetched again |
| Summarising | Replace history with a summary | Keeps the goal and decisions | Costs a model call, loses detail |
| Retrieval | Store everything, fetch by relevance | Scales far | Needs search infrastructure |

**This repo uses pruning first, then summarising.** Pruning does have a sliding flavour: a moving line
protects the newest tool output and clears what is behind it. But messages are never dropped, only
emptied.

```
tokens in use
 100% ┤ the API would refuse
  80% ┤━━━━━━━━━━━ SUMMARISE: history becomes 3 messages (rare, costs a call)
      │      ╱╲
      │    ╱   ╲ ╱   PRUNE: after every turn, cheap, only touches old tool results
      │  ╱      ╳
   0% ┼───────────────────────▶ turns
```

---

## Part 4: Pruning, line by line

`prune_tool_outputs` ([`context/manager.py:240-274`](../context/manager.py#L240-L274)). Runs at the end of every turn. No model call.

**Why tool results?** They are the bulkiest messages and the first to go stale. And they can be fetched
again: the file is still on disk. The model keeps the record *that* it read the file, and loses only the
content.

**The rules:**
1. Results after the last assistant message are never cleared: the model asked for them and has not read them yet.
2. Walk **backwards**, newest first, adding up tool tokens.
3. The newest **40,000** are protected (`PRUNE_PROTECT_TOKENS`, [`context/manager.py:40`](../context/manager.py#L40)).
4. Anything older is a candidate.
5. If the candidates total less than **20,000**, do nothing (`PRUNE_MINIMUM_TOKENS`).
6. Otherwise replace each one's content with `[Old tool result content cleared]`.

**Measured:** eight results of about 10,000 tokens each. The newest three stayed, the oldest five were
cleared, and calling it again cleared nothing.

Why three and not four? Each measured 10,001 tokens, so the fourth took the total to 40,004, just over
the line.

**Why have a minimum (rule 5)?** Because of caching. Providers cache the unchanged *beginning* of a
request and charge much less for it. Changing an old message breaks the cache from that point on. So
prune rarely and in bulk, not a little every turn.

**Why stop at an already pruned message ([`context/manager.py:253`](../context/manager.py#L253))?** Everything older was handled last
time.

---

## Part 5: Compaction, line by line

**When:** `needs_compression` ([`context/manager.py:160-165`](../context/manager.py#L160-L165)): the last reported total exceeds 80% of
`context_window`. With the default 256,000 that is above 204,800. Verified at the exact boundary.

**Why 80% and not 100%?** You need space for the summary request, the model's reply, and the tool
results of the coming turn. And the number is from the *previous* call, so it is always a little behind.

**How:** `ChatCompactor.compress` ([`context/compaction.py:57`](../context/compaction.py#L57)):
1. Turn the history into plain text, each piece shortened: tool results to 2,000 characters, assistant
   text to 3,000, user text to 1,500, arguments to 500 ([`context/compaction.py:12-55`](../context/compaction.py#L12-L55)).
2. Ask the model for a summary using a strict template, without streaming or tools.
3. On any failure, return nothing, and carry on with the full history.

**The template** ([`prompts/system.py:301`](../prompts/system.py#L301)) has seven headings: original goal, completed actions, current
state, work in progress, remaining tasks, next step, key context. Each prevents a known failure:

| Without it the agent would… | Heading |
|---|---|
| forget what you asked | ORIGINAL GOAL |
| do finished work again | COMPLETED ACTIONS (DO NOT REPEAT) |
| ignore your constraints | KEY CONTEXT |
| hesitate | NEXT STEP |

**What replaces the history** ([`context/manager.py:178-238`](../context/manager.py#L178-L238)): three messages.
1. *user*: "Here is the summary of earlier work."
2. *assistant*: "I understand, I will not repeat completed actions."
3. *user*: "Continue with the remaining work."

Why invent the assistant message? Roles should alternate, and a model tends to stay consistent with what
it appears to have said already.

If your new message is what filled the window, it is kept **word for word** as the third message, in place of
the generic "continue" ([`context/manager.py:224`](../context/manager.py#L224)).

**Three lessons from bugs that were here** (details in [15](15-bugs-and-gaps.md)):

| # | What went wrong | What protects it now |
|---|---|---|
| B15 | Usage was never requested, so with some providers compaction **never** started | It is requested. If a provider still reports none, `_estimate_tokens` uses our own count |
| B16 | Your newest question was replaced by the summary | The last user message is kept |
| B31 | Only text was counted. A 5,000-word tool *call* measured **0** tokens | Tool calls are counted too |

---

## Part 6: Counting tokens

`utils/text.py`. `tiktoken` is OpenAI's tokenizer. For other models it falls back to `cl100k_base`, so
the counts are **estimates**. This repo therefore uses two sources:

| Decision | Number used | Why |
|---|---|---|
| Prune? | local estimate per message | Needed per message, before any call |
| Summarise? | the provider's reported total, else our own estimate | The provider's figure is exact and includes the schemas |
| Cut a file? | local estimate | Must be decided before sending |

`truncate_text` ([`utils/text.py:35`](../utils/text.py#L35)) cuts on whole lines and adds a note. If not even one line fits, it
uses binary search to find the longest prefix that does.

---

## Part 7: Change it yourself

| I want to… | Change |
|---|---|
| Prune sooner or later | `PRUNE_PROTECT_TOKENS`, `PRUNE_MINIMUM_TOKENS` at [`context/manager.py:40-41`](../context/manager.py#L40-L41) |
| Summarise at 70% | `0.8` at [`context/manager.py:165`](../context/manager.py#L165) |
| Match a smaller model | `[model]` `context_window = 32000` in `config.toml`. **Do this whenever you change model** |
| Change what a summary keeps | `get_compression_prompt`, [`prompts/system.py:301`](../prompts/system.py#L301) |
| Never prune one tool's results | Store the tool name on `MessageItem` and skip it at [`context/manager.py:252`](../context/manager.py#L252) |
| Add a section to the system prompt | Write `_get_x_section()` in `prompts/system.py` and append it in `get_system_prompt` |
| Add something to every request | `get_messages`, [`context/manager.py:144`](../context/manager.py#L144) |

### Add a real sliding window (tested)
In `context/manager.py`, add `WINDOW_TOKENS = 100_000` beside the other constants, use
`for item in self._window():` in `get_messages`, and add:
```python
def _window(self) -> list[MessageItem]:
    kept: list[MessageItem] = []
    total = 0
    for item in reversed(self._messages):
        total += item.token_count or 0
        if kept and total > self.WINDOW_TOKENS:
            break
        kept.append(item)
    kept.reverse()
    while kept and kept[0].role != "user":
        kept.pop(0)
    return kept
```
The last loop matters most. The window must start at a **user** message. If it began with a `tool`
message whose request was cut off, the API would reject it. Tested with 12 messages and a small budget:
it kept the last two complete exchanges.

---

## Part 8: Interview questions

**How do you handle long conversations?** Two levels. Cheap pruning of old tool output after every turn,
then a structured summary at 80% of the window. Subagents also keep exploration out of the main window.

**Why not just buy a bigger window?** Cost grows every turn, and quality drops as it fills.

**What do you lose when you summarise?** Exact details. So the template asks for file paths and function
names, and the agent can read the files again.

**How would you test a compaction prompt?** Take real long sessions, compact at a fixed point, continue,
and compare: was the task finished, was work repeated, were constraints kept?

**What would you put last in the prompt, and why?** The newest message. The end of the context gets strong
attention, and putting changing content last protects the cache.

## Recall check
1. Name the five moves with one example each from this repo.
2. What do 40,000 and 20,000 mean?
3. Why is pruning done in bulk?
4. What three messages replace the history?
5. Why must a sliding window start at a user message?

<details><summary>Answers</summary>

1. Write (`memory`), select (`grep`), trim (pruning), compress (compaction), isolate (subagents).
2. The newest 40,000 tool tokens are protected; pruning runs only if it frees at least 20,000.
3. Each change to old messages breaks the provider's cache from that point.
4. A user message with the summary, an assistant acknowledgement, a user "continue".
5. A `tool` message without its request is an API error.
</details>

**Sources:** [Anthropic, Effective context engineering for AI agents](https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents) ·
[Lost in the Middle](https://arxiv.org/abs/2307.03172) ·
[Claude cookbook: clearing, compaction and memory](https://platform.claude.com/cookbook/tool-use-context-engineering-context-engineering-tools)
