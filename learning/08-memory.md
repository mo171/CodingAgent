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
| **Working** (short-term) | What am I doing now? | `ContextManager._messages` |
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
| 1 | Conversation | RAM: `ContextManager._messages` | Session | The loop | Always |
| 2 | Todo list | RAM: `TodosTool._todos` | Session | The model | When it calls `todos` |
| 3 | Recent actions | RAM: `LoopDetector._history` | Last 20 actions | The loop | Only as a warning |
| 4 | User memory | Disk: `user_memory.json` | Until deleted | The model | In the system prompt, **at the next start** |
| 5 | Sessions and checkpoints | Disk: JSON files | Until deleted | You: `/save`, `/checkpoint` | After `/resume` or `/restore` |

Note who writes: **the model decides** what goes into user memory, while **you decide** when to save a
session. There is no automatic saving. Close the program without `/save` and the conversation is gone.

---

## Part 3: Where the files are

`get_data_dir` ([`config/loader.py:21-32`](../config/loader.py#L21-L32)) decides:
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

`PersistenceManager` sets file permissions to owner only ([`agent/persistence.py:50-59`](../agent/persistence.py#L50-L59)), because
conversations may contain private code. On Windows `chmod` has little effect, so do not rely on it there.

---

## Part 4: User memory, the round trip

### Writing
1. You say "remember that I prefer pytest".
2. The system prompt tells the model to use the `memory` tool for facts about *you*, not about the project.
3. The model calls `memory(action="set", key="test_framework", value="pytest")`.
4. [`tools/builtin/memory.py:54-56`](../tools/builtin/memory.py#L54-L56) loads the file, changes one entry, writes it all back.

```json
{"entries": {"test_framework": "pytest"}}
```

### Reading
1. At the next start, `Session._load_memory` ([`agent/session.py:53-74`](../agent/session.py#L53-L74)) reads the file.
2. It becomes a short list: `- test_framework: pytest`.
3. `ContextManager` passes it to the prompt, under *Remembered Context* ([`prompts/system.py:215`](../prompts/system.py#L215)).

### The timing people get wrong
Memory enters the prompt **once, at start**. Verified: after saving `editor: vim`, this session's prompt
did not contain it, and the next session's did.

In the *same* session the model still knows, because the tool call is in the conversation. If that gets
summarised away, the fact is gone until the next start. The recipe in Part 6 fixes that.

### The dangerous bug
[`tools/builtin/memory.py:44`](../tools/builtin/memory.py#L44) writes without naming an encoding. On Windows that means cp1252, which has no
emoji. Python opens the file (**emptying it**), and then fails to encode the text. Verified: two saved
memories, then one value with ☕, and the file was **0 bytes** (B10).

The fix has two parts, and both are good general habits:
```python
tmp = path.with_suffix(".tmp")
tmp.write_text(json.dumps(memory, indent=2, ensure_ascii=False), encoding="utf-8")
tmp.replace(path)                       # swap in one step
```
Name the encoding, and write to a temporary file first. If anything fails, the old file is untouched. This
is called an **atomic write**.

---

## Part 5: Sessions and checkpoints

### What is saved
`SessionSnapshot` ([`agent/persistence.py:13-19`](../agent/persistence.py#L13-L19)): id, created and updated times, turn count, all messages,
and token totals.

**What is not saved:** todos, the loop detector's history, the model name, the approval mode, the working
directory, and your files. So `/restore` rolls back the **conversation, not your code**. Use git for that.

### Session or checkpoint?

| | `/save` | `/checkpoint` |
|---|---|---|
| File name | session id | session id plus time |
| Saving again | overwrites | adds another |
| Think of it as | Save | Save as |
| Load with | `/resume <id>` | `/restore <id>` |

### How resuming works
[`main.py:210-251`](../main.py#L210-L251):
1. Load the snapshot.
2. Build a **new** `Session` and initialise it. This makes a *fresh* system prompt, with today's date,
   current tools and current memory.
3. Replay each saved message with `add_user_message`, `add_assistant_message` or `add_tool_result`. The
   saved system message is skipped.
4. Close the old session's connections and swap: `self.agent.session = session`.

Step 2 is a smart choice: an old prompt could mention tools that no longer exist.

### Broken today
- After `/resume` or `/restore`, **approval questions stop**, because the new session never receives the
  callback. Everything is approved. Verified (B6).
- `/restore` finishes its work, then crashes while printing the success message (B13).
- `/checkpoints` is in the help text but does not exist (B35).

---

## Part 6: Change it yourself

### Make new memories visible immediately (tested)
Add to `ContextManager`:
```python
def refresh_system_prompt(self, user_memory: str | None, tools: list[Tool]) -> None:
    self._system_prompt = get_system_prompt(self.config, user_memory, tools)
```
and in the loop, after the tool results are stored ([`agent/agent.py:153`](../agent/agent.py#L153)):
```python
if any(tc.name == "memory" for tc in tool_calls):
    self.session.context_manager.refresh_system_prompt(
        self.session._load_memory(), self.session.tool_registry.get_tools()
    )
```
If you also added the parallel recipe from [05](05-agent-and-react-loop.md), that code empties `tool_calls`, so
check a copy taken before it.

**The trade-off to mention:** changing the system prompt breaks the provider's cache for the whole
request. Fine, because memory changes rarely.

### Add `/checkpoints` (tested)
In `agent/persistence.py`:
```python
def list_checkpoints(self) -> list[str]:
    return sorted((p.stem for p in self.checkpoints_dir.glob("*.json")), reverse=True)
```
In `main.py`, a new branch in `_handle_command`:
```python
elif cmd_name == "/checkpoints":
    for checkpoint_id in PersistenceManager(self.config).list_checkpoints():
        console.print(f"  • {checkpoint_id}")
```

### Other changes

| I want to… | Where |
|---|---|
| Save automatically | In `main.py`, after `_process_message` in `run_interactive`, build a snapshot and call `save_session` |
| Save one more field | `SessionSnapshot`: the field, `to_dict`, `from_dict`. Then set it in `/save` and `/checkpoint`, and read it in `/resume` and `/restore`. Use `data.get(...)` so old files still load |
| Limit memory size | [`tools/builtin/memory.py:54`](../tools/builtin/memory.py#L54): refuse when there are too many entries |
| Memory per project | `data_dir` in `config.toml` |

`/save` and `/checkpoint` contain the same code, as do `/resume` and `/restore`. Suggesting
`_snapshot()` and `_load_into_session()` helpers shows good judgement.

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
3. What does `/restore` not restore?
4. Why does saving an emoji destroy old memories on Windows?
5. In one sentence, why is this not an LSTM?

<details><summary>Answers</summary>

1. `user_memory.json`, and saved sessions and checkpoints.
2. At the next session start.
3. Your files, todos, model, approval mode.
4. The file is emptied on opening, then encoding fails.
5. An LSTM is a trained neural network layer; this is text that our code stores and re-sends.
</details>

**Sources:** [CoALA: Cognitive Architectures for Language Agents](https://arxiv.org/pdf/2309.02427) ·
[IBM, What is AI agent memory?](https://www.ibm.com/think/topics/ai-agent-memory)
