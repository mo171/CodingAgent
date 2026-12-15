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
| `before_agent` | When you send a message ([`agent/agent.py:22`](../agent/agent.py#L22)) | `AI_AGENT_USER_MESSAGE` |
| `before_tool` | After validation, **before** approval ([`tools/registry.py:99`](../tools/registry.py#L99)) | `AI_AGENT_TOOL_NAME`, `AI_AGENT_TOOL_PARAMS` |
| `after_tool` | After every tool, including failures ([`tools/registry.py:143`](../tools/registry.py#L143)) | those, plus `AI_AGENT_TOOL_RESULT` |
| `after_agent` | When the answer is complete ([`agent/agent.py:34`](../agent/agent.py#L34)) | message, plus `AI_AGENT_RESPONSE` |
| `on_error` | **Never** (B22) | `AI_AGENT_ERROR` |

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
([`config/config.py:87-91`](../config/config.py#L87-L91)).

### Running one
`hooks/hook_system.py`:
1. Keep only enabled hooks, and only if `hooks_enabled` is true ([`hooks/hook_system.py:16-17`](../hooks/hook_system.py#L16-L17)).
2. Copy the environment and add the `AI_AGENT_` values ([`hooks/hook_system.py:62-82`](../hooks/hook_system.py#L62-L82)).
3. `command`: run it through the shell. `script`: write it to a temporary `.sh` file, run that, delete it
   ([`hooks/hook_system.py:24-34`](../hooks/hook_system.py#L24-L34)).
4. Wait up to `timeout_sec`, then kill it.
5. Any error is printed and ignored ([`hooks/hook_system.py:35`](../hooks/hook_system.py#L35)). A broken hook must not break the agent.

**Why environment variables?** Every language can read them, and they avoid quoting problems on a command
line. Their weakness is size: Windows limits them, and `AI_AGENT_TOOL_RESULT` can be large. Sending JSON on
standard input would be sturdier.

Hooks run **one after another and the agent waits**. A 5 second hook on `before_tool` adds 5 seconds to
every tool call.

### The sample
`scripts/test_tool.py` reads the variables and adds a line to `.ai-agent/hook.log`.

---

## Part 3: Weak points

1. **`on_error` never fires.** `trigger_on_error` exists, but nothing calls it (B22). Verified with a
   failing API.
2. **A hook cannot block.** Verified: a `before_tool` hook that exits with 1 changed nothing (B23). The exit
   code and output are thrown away.
3. **`after_agent` fails when there is no answer.** After an API error the response is `None`, which is not
   allowed in an environment. It prints `environment can only contain strings`.
4. **Secrets are shared.** Hooks receive your full environment. Verified: `API_KEY` was visible.
5. **`script` hooks do not work on Windows**, because they are written as bash files.
6. **`python3` on Windows** may not exist. Your `config.toml` uses it. Use `python`.
7. **There is no filter by tool.** An `after_tool` formatter runs after every `read_file` as well.

---

## Part 4: Change it yourself

### Let `before_tool` block an action (tested)
Three edits. The rule: **exit code 2 blocks**, and the hook's error text tells the model why.

**1.** `hooks/hook_system.py`: `_run_command` returns the result instead of discarding it.
```python
_, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
return process.returncode, stderr.decode("utf-8", errors="replace").strip()
```
After the timeout branch, `return None, "hook timed out"`. Then make `_run_hook` `return` what
`_run_command` gives, and `return None, str(e)` in its `except`.

**2.** `trigger_before_tool` reports a refusal:
```python
for hook in self.hooks:
    if hook.trigger == HookTrigger.BEFORE_TOOL:
        exit_code, stderr = await self._run_hook(hook, env)
        if exit_code == 2:
            return stderr or f"blocked by hook '{hook.name}'"
return None
```

**3.** [`tools/registry.py:99`](../tools/registry.py#L99) listens:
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
| Make `on_error` work | In the `ERROR` branch at [`agent/agent.py:72`](../agent/agent.py#L72): `await self.session.hook_system.trigger_on_error(RuntimeError(event.error))` |
| Fix `after_agent` | `agent_response or ""` at [`hooks/hook_system.py:103`](../hooks/hook_system.py#L103) |
| Run a hook for one tool only | Add `tool: str \| None = None` to `HookConfig`, and compare it in the two tool triggers |
| Add an event such as `on_compaction` | A member in `HookTrigger`, a `trigger_…` method, and a call at [`agent/agent.py:50`](../agent/agent.py#L50) |
| Hide secrets from hooks | Filter in `_build_env`, as [`tools/builtin/shell.py:143`](../tools/builtin/shell.py#L143) does |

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
2. Name the five triggers. Which never fires?
3. How does a hook learn which tool is running?
4. What are the three edits that make blocking possible?

<details><summary>Answers</summary>

1. `hooks_enabled = true`.
2. `before_agent`, `after_agent`, `before_tool`, `after_tool`, `on_error`. The last never fires.
3. The environment variable `AI_AGENT_TOOL_NAME`.
4. Return the exit code, report a refusal from `trigger_before_tool`, and check it in `invoke`.
</details>

**Sources:** [Claude Code hooks reference](https://code.claude.com/docs/en/hooks)
