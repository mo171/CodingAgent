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
| `after_agent` | When the run has ended, however it ended ([`agent/run.py`](../agent/run.py)) | message, `AI_AGENT_STATUS` (`completed`, `stopped` or `failed`), and `AI_AGENT_RESPONSE` if completed |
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
5. Any error is printed and ignored ([`hooks/hook_system.py:47`](../hooks/hook_system.py#L47)). A broken hook must not break the agent.

**Why environment variables?** Every language can read them, and they avoid quoting problems on a command
line. Their weakness is size: operating systems limit them, so values over 100,000 bytes are cut
([`hooks/hook_system.py:81`](../hooks/hook_system.py#L81)). Sending JSON on standard input would be sturdier.

Hooks run **one after another and the agent waits**. A 5 second hook on `before_tool` adds 5 seconds to
every tool call.

### The sample
`scripts/test_tool.py` reads the variables and adds a line to `.ai-agent/hook.log`.

---

## Part 3: Weak points

1. **A hook cannot block.** Its exit code and output are thrown away. Part 4 changes that.
2. **Secrets are shared.** Hooks receive your full environment, including an exported `API_KEY`. A key in `config.toml`
   is not passed on, but a hook can still read the file. Remember it before you copy one from the internet.
3. **There is no filter by tool.** An `after_tool` formatter runs after every `read_file` as well.
4. **`python3` on Windows** may be only a link to the Microsoft Store. Your `config.toml` uses it. Use `python`.

**Fixed on 15 Dec 2026 (B22):** `on_error` never fired, because nothing called it. `after_agent` failed when there
was no answer, because `None` is not allowed in an environment. `script` hooks did not run on Windows.

---

## Part 4: Change it yourself

### Let `before_tool` block an action (tested)
Three edits. The rule: **exit code 2 blocks**, and the hook's error text tells the model why.

**1.** `hooks/hook_system.py`: `_run_command` returns the result instead of discarding it.
```python
_, stderr = await asyncio.wait_for(process.communicate(stdin_data), timeout=timeout)
return process.returncode, stderr.decode("utf-8", errors="replace").strip()
```
After the timeout branch, `return None, "hook timed out"`. Then make `_run_hook` `return` what `_run_command`
gives in **all three** places (`command`, Windows script, other script), and `return None, str(e)` in its `except`.

**2.** `trigger_before_tool` reports a refusal:
```python
for hook in self.hooks:
    if hook.trigger == HookTrigger.BEFORE_TOOL:
        exit_code, stderr = await self._run_hook(hook, env)
        if exit_code == 2:
            return stderr or f"blocked by hook '{hook.name}'"
return None
```

**3.** [`tools/registry.py:102`](../tools/registry.py#L102) listens:
```python
blocked = await hook_system.trigger_before_tool(name, params)
if blocked:
    return ToolResult.error_result(f"Blocked by hook: {blocked}")
```

**A guard that uses it:**
```python
import json, os, sys

params = json.loads(os.environ["AI_AGENT_TOOL_PARAMS"])
if ".env" in params.get("path", ""):
    print("reading .env is not allowed", file=sys.stderr)
    sys.exit(2)
```
Tested: reading `.env` returned `Error: Blocked by hook: reading .env is not allowed`, and other files read
normally.

**A decision to explain:** here a hook that crashes or times out lets the action through (*fail open*).
That suits formatting. For a security rule you would want *fail closed*.

### Other changes

| I want to… | Where |
|---|---|
| Run a hook for one tool only | Add `tool: str \| None = None` to `HookConfig`, and compare it in the two tool triggers |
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
