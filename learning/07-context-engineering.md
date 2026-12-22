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
| **Trim** | Remove what is stale | `clear_old_results`, `shorten_results` |
| **Compress** | Replace with a summary | `Run._make_room`, `context/summary.py` |
| **Isolate** | Give a job its own window | Subagents |

You can place every technique you hear about in one of these five.

---

## Part 2: What is in the window

`Conversation.messages` in [`context/conversation.py`](../context/conversation.py) builds it: the system prompt, then what the log says should be shown.
Tool schemas travel beside it in the `tools` field and cost tokens too.

| Piece | Measured size | Changes? |
|---|---|---|
| System prompt | about 3,200 tokens | Fixed for the session |
| Tool schemas (12 tools, 2 subagents) | about 2,400 tokens | Fixed, unless tools are added |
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

### A log that is only added to
The conversation is a list of `Entry`. **No entry is ever changed or removed.** Clearing an old result or summarising
the start adds an entry that *says so*, and `messages()` obeys it:

```
log                                      what the model sees
 0 USER       "fix the tests"            system prompt
 1 ASSISTANT  calls read_file            user: summary of 0-3, facts,
 2 RESULT     9,000 tokens                     and "fix the tests" word for word
 3 ASSISTANT  calls read_file            assistant: calls shell
 4 ...                                   tool: result
 9 SUMMARY    until=4  "..."
```

Why? Before, five functions edited one list. Each was careful, and together they lost things: a result nobody had
read, the end of a long request, or the request itself. Now one function decides what is shown, and looking changes nothing.

It also keeps apart what looks the same to the API. A `NOTE` from the harness and a message of the `USER` are both sent as
*user*, but only one of them is your request.

### Rules that are checked before every request
`find_broken_rules`: every call has exactly one result, every unread result is there, the current request is there word
for word. In the tests a broken rule is an error, in real use a line in the log. `tests/test_random_runs.py` tries to break them.

---

## Part 3: Is it a sliding window?

**No.** This is a question you were right to ask, and here is the precise answer.

| Strategy | How it works | Good | Bad |
|---|---|---|---|
| Sliding window | Keep only the last N messages or tokens | Simple, cheap | Forgets the original goal |
| Pruning | Blank out old tool results, keep the rest | Keeps the story | Details must be fetched again |
| Summarising | Replace history with a summary | Keeps the goal and decisions | Costs a model call, loses detail |
| Retrieval | Store everything, fetch by relevance | Scales far | Needs search infrastructure |

**This repo clears old results first, then summarises.** Clearing does have a sliding flavour: a moving line
protects the newest tool output. But the messages stay, only emptied.

```
tokens in use
 100% ┤ the API would refuse
  94% ┤━━━━━━━━━━━ SUMMARISE the start, keep the last 20,000 tokens (rare, costs a call)
      │      ╱╲
      │    ╱   ╲ ╱   CLEAR: before a request, cheap, only old tool results
      │  ╱      ╳
   0% ┼───────────────────────▶ turns
```

---

## Part 4: Making room

`Run._make_room` in [`agent/run.py`](../agent/run.py) runs before **every** request. Cheap ways first:

| # | Way | When | Costs |
|---|---|---|---|
| 1 | `clear_old_results` | Read results beyond the newest 40,000 tokens make up at least 20,000 | Nothing |
| 2 | Summarise the start | The request does not fit, and the part to replace is large enough to be worth it | One model call |
| 3 | `shorten_results` | It still does not fit, for example after three huge results at once | Nothing |

In a small window the numbers shrink with the free room.

**Why tool results?** They are the bulkiest messages and the first to go stale. And they can be fetched again: the file
is still on disk. The model keeps the record *that* it read the file.

**Why clear in bulk?** Providers cache the unchanged *beginning* of a request and charge much less for it. Changing an
old message breaks the cache from that point on. So rarely and a lot, not a little every turn.

**Never cleared:** results the model has not answered yet. It asked for them. A reply that broke off with an error does
not count as an answer.

**Shortened, not lost:** a long result keeps its start and its end, where errors stand. The whole text goes into a file in
`data_dir/results`, and its path stands on top, so the model can look up the part it needs.

### What a summary consists of
The model writes the story ([`prompts/system.py`](../prompts/system.py) has the template). The harness adds what it knows for sure
([`context/summary.py`](../context/summary.py)): earlier requests, files changed, files read, the last command and whether it worked, open
to-dos. *A summary can forget these. A list cannot.* Your current request is not summarised at all.

**If no summary can be written,** the last 15 steps take its place, by rule. So there is always room afterwards, and
nobody pays for a new attempt on every turn.

**Where the cut may be:** before a message of the user or the model, never between a call and its result, never past an
unread result.

---

## Part 5: How large may a request be?

`Conversation.limit`. The window, minus room for the reply (15%, at most 16,000 tokens). Two corrections:

| Correction | Why |
|---|---|
| The provider counted more than we did → the limit falls by that factor | We count with OpenAI's tokenizer. Others count differently |
| The provider refused a request as too long → 70% of its size is the new limit, make room, ask again, at most twice | `context_window` in the settings may simply be wrong |

Neither ever makes it *less* careful than our own count. Both are forgotten when you switch the model.

**Lessons from bugs that were here** (details in [15](15-bugs-and-gaps.md)):

| # | What went wrong | What protects it now |
|---|---|---|
| B15 | Usage was never requested, so with some providers compaction **never** started | Our own count is the basis. Usage only corrects it |
| B16 | Your newest question was replaced by the summary | The current request is a rule, checked before each request |
| B31 | Only text was counted. A 5,000-word tool *call* measured **0** tokens | Tool calls are counted too |
| B70 | New results were not counted until the next reply | Everything is counted before it is sent |

---

## Part 6: Counting tokens

`utils/text.py`. `tiktoken` is OpenAI's tokenizer. For other models it falls back to `cl100k_base`, so
the counts are **estimates**. That is why the limit learns from what the provider reports (Part 5).

`truncate_text` ([`utils/text.py:35`](../utils/text.py#L35)) cuts on whole lines and adds a note. If not even one line fits, it
uses binary search to find the longest prefix that does.

---

## Part 7: Change it yourself

| I want to… | Change |
|---|---|
| Clear sooner or later | `KEEP_RESULT_TOKENS`, `CLEAR_AT_LEAST_TOKENS` in `context/conversation.py` |
| Keep more word for word | `KEEP_RECENT_TOKENS` there |
| Match a smaller model | `[model]` `context_window = 32000` in `config.toml`. **Do this whenever you change model** |
| Change what a summary keeps | The template is `get_compression_prompt` in `prompts/system.py`, the facts are `_describe_facts` in `context/summary.py` |
| Add a section to the system prompt | Write `_get_x_section()` in `prompts/system.py` and append it in `get_system_prompt` |
| Add something to every request | `Conversation._build` |

---

## Part 8: Interview questions

**How do you handle long conversations?** Two levels. Old tool output is cleared in bulk,
then the start is summarised when a request would not fit. The last part stays word for word. Subagents also keep exploration out of the main window.

**Why not just buy a bigger window?** Cost grows every turn, and quality drops as it fills.

**What do you lose when you summarise?** Exact details. So the template asks for file paths and function
names, and the agent can read the files again.

**How would you test a compaction prompt?** Take real long sessions, compact at a fixed point, continue,
and compare: was the task finished, was work repeated, were constraints kept?

**What would you put last in the prompt, and why?** The newest message. The end of the context gets strong
attention, and putting changing content last protects the cache.

## Recall check
1. Name the five moves with one example each from this repo.
2. What do 40,000 and 20,000 mean in `clear_old_results`?
3. Why are results cleared in bulk?
4. Which parts of a summary does the harness write itself, and why?
5. Why is nothing in the log ever changed?

<details><summary>Answers</summary>

1. Write (`memory`), select (`grep`), trim (clearing), compress (summary), isolate (subagents).
2. The newest 40,000 tool tokens are protected; clearing happens only if it frees at least 20,000.
3. Each change to old messages breaks the provider's cache from that point.
4. Earlier requests, files, the last command, to-dos. It knows them for sure, and a model could forget them.
5. So that only one function decides what the model sees, and nothing can be lost on the way.
</details>

**Sources:** [Anthropic, Effective context engineering for AI agents](https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents) ·
[Lost in the Middle](https://arxiv.org/abs/2307.03172) ·
[Claude cookbook: clearing, compaction and memory](https://platform.claude.com/cookbook/tool-use-context-engineering-context-engineering-tools)
