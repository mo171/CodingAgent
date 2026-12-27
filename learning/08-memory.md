# 08 · Memory

**You will learn:** the kinds of memory an agent can have, what an LSTM is and why it is *not* what this
repo uses, and exactly what is saved, where, when and how.

---

## Part 1: The idea

### The model remembers nothing
Between two API calls a model forgets everything. So "memory" in an agent always means one thing: **text
your program stores and puts back into the prompt**.

### The kinds of memory
A widely used framework (CoALA) borrows its names from psychology:

| Type | Question | In this repo |
|---|---|---|
| **Working** (short-term) | What am I doing now? | `Conversation._log` |
| **Episodic** | What happened before? | Saved sessions and checkpoints |
| **Semantic** | What facts do I know? | `user_memory.json` |
| **Procedural** | How do I do things? | The system prompt, `AGENT.MD`, the tools' code |

### LSTM, short-term and long-term: clear this up
The words are similar, so people mix them up. Do not say "LSTM" about this project.

| | LSTM | This agent's memory |
|---|---|---|
| Stands for | Long Short-Term Memory | (not an abbreviation) |
| Is | A neural network **layer**, from 1997 | Text in a list and in files |
| Works by | Learned gates deciding what a vector keeps or forgets | Your Python deciding what to store and send |
| Is trained | yes | no |
| Can you read it | No, it is numbers | Yes, open the file |

Modern language models are **transformers**. They have no LSTM inside. They look at all the tokens in the
window at once using attention, which is precisely why the window has a limit and you must manage it.

If an interviewer asks, say: *"No LSTM here. Short-term memory is the message list, long-term memory is a
JSON file that I inject into the system prompt."*

---

## Part 2: The five places this repo remembers things

| # | What | Stored in | Lifetime | Written by | The model sees it |
|---|---|---|---|---|---|
| 1 | Conversation | RAM: `Conversation._log` | Session | The loop | Always |
| 2 | Todo list | RAM: `TodosTool._todos` | Session | The model | When it calls `todos` |
| 3 | Recent tool results | RAM: `Progress` | One run | The loop | Only as a warning |
| 4 | User memory | Disk: `user_memory.json` | Until deleted | The model | In the system prompt, **at the next start** |
| 5 | Sessions and checkpoints | Disk: JSON files | Until deleted | You: `/save`, `/checkpoint` | After `/resume` or `/restore` |

Note who writes: **the model decides** what goes into user memory, while **you decide** when to save a
session. There is no automatic saving. Close the program without `/save` and the conversation is gone.

---

## Part 3: Where the files are

`get_data_dir` ([`config/loader.py:22-33`](../config/loader.py#L22-L33)) decides:
1. `data_dir` in `config.toml`, if set. Relative paths start at the working directory.
2. Otherwise the operating system's data folder. On your PC that is
   `C:\Users\<you>\AppData\Local\ai-agent\ai-agent`.

```
<data folder>/
├── user_memory.json                      facts about you
├── sessions/<session-id>.json            one per /save, overwritten by the next /save
└── checkpoints/<session-id>_<time>.json  one per /checkpoint, never overwritten
```
**Important:** by default this folder is shared by *all* your projects. A preference saved in one appears
in every other. Set `data_dir = ".ai-agent/data"` to keep one project separate. That path is already
ignored by git.

`PersistenceManager` sets file permissions to owner only ([`agent/persistence.py:55-64`](../agent/persistence.py#L55-L64)), because
conversations may contain private code. On Windows `chmod` has little effect, so do not rely on it there.

---

## Part 4: User memory, the round trip

### Writing
1. You say "remember that I prefer pytest".
2. The system prompt tells the model to use the `memory` tool for facts about *you*, not about the project.
3. The model calls `memory(action="set", key="test_framework", value="pytest")`.
4. [`tools/builtin/memory.py:77-79`](../tools/builtin/memory.py#L77-L79) loads the file, changes one entry, writes it all back.

```json
{"entries": {"test_framework": "pytest"}}
```

### Reading
1. At the next start, `Session._load_memory` ([`agent/session.py:52-65`](../agent/session.py#L52-L65)) reads the file.
2. It becomes a short list: `- test_framework: pytest`.
3. `Conversation` passes it to the prompt, under *Remembered Context* ([`prompts/system.py:215`](../prompts/system.py#L215)).

### The timing people get wrong
Memory enters the prompt **once, at start**. Verified: after saving `editor: vim`, this session's prompt
did not contain it, and the next session's did.

In the *same* session the model still knows, because the tool call is in the conversation. If that gets
summarised away, the fact is gone until the next start. The recipe in Part 6 fixes that.

### Writing safely
Saving memory once had a nasty bug. The file was written without naming an encoding. On Windows that means
cp1252, which has no emoji. Python opened the file (**emptying it**), and then failed to encode the text: one ☕
erased everything (B10).

[`tools/builtin/memory.py:56-66`](../tools/builtin/memory.py#L56-L66) now does it in two steps:
```python
temporary_path = path.with_suffix(".tmp")
temporary_path.write_text(json.dumps(memory, ...), encoding="utf-8")
temporary_path.replace(path)            # swap in one step
```
Name the encoding, and write to a second file first. If anything fails, the old file is untouched. This is
called an **atomic write**. Learn it: it applies to every file you cannot afford to lose.

Reading is careful as well ([`tools/builtin/memory.py:12`](../tools/builtin/memory.py#L12)). It accepts files in the old encoding, and moves a damaged file
aside as `user_memory.damaged.json` rather than overwriting it.

---

## Part 5: Sessions and checkpoints

### What is saved
`SessionSnapshot` ([`agent/persistence.py:18-24`](../agent/persistence.py#L18-L24)): id, created and updated times, turn count, all messages,
and token totals.

A checkpoint also has a `.zip` with the files of the project. `/restore` shows which of them differ and asks
whether they should come back too. `/save` keeps only the conversation.

**What is not saved:** todos, the model name and the approval mode.

### Session or checkpoint?

| | `/save` | `/checkpoint` |
|---|---|---|
| File name | session id | session id, time, and the name if you give one |
| Saving again | overwrites | adds another |
| Think of it as | Save | Save as |
| List with | `/sessions` | `/checkpoints` |
| Load with | `/resume <id>` | `/restore <id>` |

### How resuming works
[`main.py:134`](../main.py#L134), shared by `/resume` and `/restore`:
1. Load the snapshot.
2. Build a **new** `Session` and initialise it. This makes a *fresh* system prompt, with today's date,
   current tools and current memory.
3. Replay each saved message with `add_user_message`, `add_assistant_message` or `add_tool_result`. The
   saved system message is skipped.
4. Give the new session the approval callback, swap it in, and close the old one's connections.

Step 2 is a smart choice: an old prompt could mention tools that no longer exist.

### Why these share one function
`/resume` and `/restore` used to be two copies of the same 40 lines. Both copies forgot to pass on the approval
callback, so after resuming, **every risky action was approved without asking** (B6). One copy also crashed at
the end (B13). Now there is one function, so there is one place to get it right. That is the real argument
against copied code: *bugs get copied too.*

---

## Part 5b: Undo

`/undo` takes back what the last request did to your files. Again, and it takes back the one before.

```
request starts ──▶ new step (empty)
                     │
write / edit ───────▶│ copy of this one file, then write
command ────────────▶│ copy of every file that is new or changed since the last look, then run,
                     │ then compare: which files are different now?
                     ▼
              step = { file: state before, state after }

/undo ──▶ now == after?  yes ──▶ bring back "before"
                         no  ──▶ somebody else changed it: say so, then ask
```

| Question | Answer |
|---|---|
| Why a copy *before* every command? | Afterwards one can see *that* a file changed, but its old content is gone |
| Is that not slow? | Only the first time: about 2 seconds for 4,600 files (96 MB). After that only files with a new time or size are read |
| Where are the copies? | One after the other in **one** temporary file in the data folder. One file per copy took 14.6 seconds instead of 1.1. The system deletes it when the program ends, also after a crash |
| Why not git, as Cline does? | It would write into your repository, or need one of its own. Git keeps only a reference for a repository inside another, and may change line ends |
| Does the model know? | Yes, a note says so. It also has to read a file again before it may edit it |

**What it cannot bring back:** files that git ignores and a command changed, files over 5 MB, more than 500 MB in one session,
commits, databases, and anything a command did outside the project. Files without a copy are named and left alone. Undo ends with
the program; a checkpoint stays.

The code: `workspace/history.py` keeps and compares, `workspace/workspace.py` watches and writes, `main.py` asks you.

---

## Part 6: Change it yourself

### Make new memories visible immediately (tested)
Add to `Conversation`:
```python
def refresh_system_prompt(self, user_memory: str | None, tools: list[Tool]) -> None:
    self._system_prompt = get_system_prompt(self.config, user_memory, tools)
```
and in the loop, after the tool results are stored ([`agent/agent.py:166`](../agent/agent.py#L166)):
```python
if any(tc.name == "memory" for tc in tool_calls):
    self.session.conversation.refresh_system_prompt(
        self.session._load_memory(), self.session.tool_registry.get_tools()
    )
```
If you also added the parallel recipe from [05](05-agent-and-react-loop.md), that code empties `tool_calls`, so
check a copy taken before it.

**The trade-off to mention:** changing the system prompt breaks the provider's cache for the whole
request. Fine, because memory changes rarely.

### Other changes

| I want to… | Where |
|---|---|
| Save automatically | In `main.py`, after `_process_message` in `run_interactive`, call `PersistenceManager(self.config).save_session(self._create_snapshot())` |
| Save one more field | `SessionSnapshot`: the field, `to_dict`, `from_dict`. Then set it in `_create_snapshot` and read it in `_load_snapshot`, both in `main.py`. Use `data.get(...)` so old files still load |
| Limit memory size | [`tools/builtin/memory.py:77`](../tools/builtin/memory.py#L77): refuse when there are too many entries |
| Memory per project | `data_dir` in `config.toml` |

---

## Part 7: How far this design goes

Everything in user memory goes into every prompt. With 20 facts that is perfect: simple, readable, and
nothing to search. With 5,000 it fails. Then you need **retrieval**: turn each memory into an embedding,
and fetch only those close in meaning to the current question.

Say this in an interview: *"I'd start with the simple version and move to a vector store when the memory
no longer fits comfortably in the prompt."* Choosing the simple tool on purpose is a strength.

Also mention two risks. **Stale facts**: nothing here expires. **Memory poisoning**: if a web page tricks
the model into saving an instruction, it returns in *every* future session. `memory` never asks for
permission today.

## Recall check
1. Which of the five stores survive a restart?
2. When does a new memory reach the system prompt?
3. What can `/undo` not bring back?
4. Why is memory written to a second file first?
5. In one sentence, why is this not an LSTM?

<details><summary>Answers</summary>

1. `user_memory.json`, and saved sessions and checkpoints.
2. At the next session start.
3. Ignored files that a command changed, files over 5 MB, commits, databases, anything a command did outside the project.
4. Opening a file for writing empties it. If the write then fails, the old content is gone.
5. An LSTM is a trained neural network layer; this is text that our code stores and re-sends.
</details>

**Sources:** [CoALA: Cognitive Architectures for Language Agents](https://arxiv.org/pdf/2309.02427) ·
[IBM, What is AI agent memory?](https://www.ibm.com/think/topics/ai-agent-memory)
