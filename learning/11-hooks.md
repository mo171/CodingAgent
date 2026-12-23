# 11 · Hooks

**You will learn:** why hooks exist next to prompts and tools, how this repo runs them, and how to make
them able to block an action.

---

## Part 1: The idea

### Prompts ask, hooks guarantee
You can write in the prompt: "always run the formatter after editing". The model will *usually* do it.
A **hook** is a command that your program runs at a fixed moment, every time, with no model involved.

| | Decided by | Reliability | Use for |
|---|---|---|---|
| Prompt | the model | usually | Style, judgement |
| Tool | the model | when it chooses | Abilities |
| **Hook** | **your program** | **always** | Rules, logging, formatting |

Typical uses: format after each edit, log every action, send a notification, refuse to touch certain files.

### Two kinds
- **Observers** watch: logging, notifications. They cannot change what happens.
- **Gates** decide: they can stop the action. In Claude Code, a hook that runs before a tool and exits with
  code 2 blocks that tool, and its error text is shown to the model.

**This repo has observers only.** Part 4 turns one into a gate.

---

## Part 2: How this repo does it

### Five moments

| Trigger | Fires | Extra information |
|---|---|---|
| `before_agent` | When you send a message ([`agent/agent.py:23`](../agent/agent.py#L23)) | `AI_AGENT_USER_MESSAGE` |
| `before_tool` | After validation, **before** approval ([`tools/registry.py:102`](../tools/registry.py#L102)) | `AI_AGENT_TOOL_NAME`, `AI_AGENT_TOOL_PARAMS` |
| `after_tool` | After every tool, including failures ([`tools/registry.py:153`](../tools/registry.py#L153)) | those, plus `AI_AGENT_TOOL_RESULT` |
| `after_agent` | When the run has ended, however it ended ([`agent/run.py`](../agent/run.py)) | message, `AI_AGENT_STATUS` (`completed`, `stopped` or `failed`), `AI_AGENT_VERIFIED` (`yes`, `no`, or empty if there was nothing to verify), and `AI_AGENT_RESPONSE` if completed |
| `on_error` | When the run failed ([`agent/run.py`](../agent/run.py)) | `AI_AGENT_ERROR` |

Every hook also gets `AI_AGENT_TRIGGER` and `AI_AGENT_CWD`. Verified order for one request with one tool:
`before_agent, before_tool, after_tool, after_agent`.

`before_tool` does not fire for unknown tools or invalid arguments, but `after_tool` does.

### Configuration
```toml
hooks_enabled = true          # off by default: without this, nothing runs

[[hooks]]
name = "format"
trigger = "after_tool"
command = "ruff format ."     # or script = """ ... """ with several lines
tools = ["edit", "write_file"] # leave out for all tools
timeout_sec = 30
```
`[[hooks]]` with double brackets means "add an item to a list". Give `command` or `script`
([`config/config.py:108-112`](../config/config.py#L108-L112)).

### Running one
`hooks/hook_system.py`:
1. Keep only enabled hooks, and only if `hooks_enabled` is true ([`hooks/hook_system.py:20-21`](../hooks/hook_system.py#L20-L21)).
2. Copy the environment and add the `AI_AGENT_` values ([`hooks/hook_system.py:88-108`](../hooks/hook_system.py#L88-L108)).
3. `command`: run it through the shell. `script`: on Linux and macOS, write it to a temporary `.sh` file and run
   that. On Windows, hand the text to `bash`, which Git for Windows provides.
4. Wait up to `timeout_sec`, then stop it and everything it started.
5. Look at the exit code, see below. A hook that crashes or takes too long blocks nothing, but you are told once.

**Why environment variables?** Every language can read them, and they avoid quoting problems on a command
line. Their weakness is size: operating systems limit them, so values over 100,000 bytes are cut
([`hooks/hook_system.py:81`](../hooks/hook_system.py#L81)). Sending JSON on standard input would be sturdier.

Hooks run **one after another and the agent waits**. A 5 second hook on `before_tool` adds 5 seconds to
every tool call.

### What the exit code means

| | `before_tool` | `after_tool` |
|---|---|---|
| 0 | go on | nothing to say |
| 2 | **the tool does not run.** What the hook printed tells the model why | what it printed goes to the model |
| other | the hook itself has a problem: you are told | what it printed goes to the model |

So `ruff check .` as an `after_tool` hook shows the model its mistakes right after the edit.

### The sample
`scripts/test_tool.py` reads the variables and adds a line to `.ai-agent/hook.log`.

---

## Part 3: Weak points

1. **Secrets are shared.** Hooks receive your full environment, including an exported `API_KEY`. A key in `config.toml`
   is not passed on, but a hook can still read the file. Remember it before you copy one from the internet.
2. **`python3` on Windows** may be only a link to the Microsoft Store. Use `python`.
3. **A broken hook lets the action through** (*fail open*). That suits formatting. For a security rule test the hook itself.

**Fixed on 15 Dec 2026 (B22):** `on_error` never fired, because nothing called it. `after_agent` failed when there
was no answer, because `None` is not allowed in an environment. `script` hooks did not run on Windows.

---

## Part 4: Change it yourself

### A guard
```python
import json, os, sys

params = json.loads(os.environ["AI_AGENT_TOOL_PARAMS"])
if params.get("path", "").endswith(".sql"):
    print("migrations are written by hand here")
    sys.exit(2)
```

### Other changes

| I want to… | Where |
|---|---|
| Add an event such as `on_compaction` | A member in `HookTrigger`, a `trigger_…` method, and a call at [`agent/agent.py:52`](../agent/agent.py#L52) |
| Hide secrets from hooks | Filter in `_build_env`, as [`tools/builtin/shell.py:165`](../tools/builtin/shell.py#L165) does |

---

## Part 5: Interview questions

**When a hook, when a prompt?** If it must happen every time, a hook. If it needs judgement, a prompt.

**Why does `before_tool` run before approval?** As written, loggers see every attempt, even refused ones. As
a gate, it also makes sense: no need to ask a person about something a rule already forbids.

**How is this different from the approval system?** Approval is built in and asks a human. Hooks are yours
and automatic.

**What are the dangers?** A hook is arbitrary code run from a config file. Opening a project that ships its
own hooks means running its code, so a good agent asks whether you trust the folder first.

## Recall check
1. Which switch must be on for any hook to run?
2. Name the five triggers.
3. How does a hook learn which tool is running?
4. What are the three edits that make blocking possible?

<details><summary>Answers</summary>

1. `hooks_enabled = true`.
2. `before_agent`, `after_agent`, `before_tool`, `after_tool`, `on_error`.
3. The environment variable `AI_AGENT_TOOL_NAME`.
4. Return the exit code, report a refusal from `trigger_before_tool`, and check it in `invoke`.
</details>

**Sources:** [Claude Code hooks reference](https://code.claude.com/docs/en/hooks)
