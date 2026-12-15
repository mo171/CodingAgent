# 12 · Config

**You will learn:** why settings have layers, where each setting in this repo comes from, who wins when two
disagree, and how to add one.

---

## Part 1: The idea

### Three kinds of setting

| Kind | Belongs in | Why |
|---|---|---|
| **Secrets**: API keys | Environment or `.env` | Must never reach git |
| **Behaviour**: limits, modes, servers | A config file | Readable, and can be shared |
| **Instructions** for the model | `AGENT.MD` | It is prose, not data |

### Layers
Good tools read settings from general to specific, and the specific one wins: *defaults, then the
computer, then the project, then this run*. You set your preferences once and adjust one project when
needed.

### Check at the door
Check all settings **once, at start-up**, and turn them into a typed object. Then the rest of the code can
trust it. A wrong value should fail in the first second with a clear message, not an hour later inside a
tool.

---

## Part 2: How this repo does it

### Two files, two jobs

| File | Job |
|---|---|
| `config/config.py` | **What** settings exist: names, types, defaults, limits |
| `config/loader.py` | **Where** they come from: find, read, merge |

### The path of a setting
```
 OS config folder/config.toml ─┐
                               ├─ merge (project wins) ─▶ dict ─▶ Config(**dict) ─▶ everywhere
 .ai-agent/config.toml ────────┘                           ▲
 AGENT.MD ── developer_instructions, if not already set ───┘
 .env / environment ── read directly, each time a property is used
```
1. `load_dotenv(override=False)` runs when the module is imported ([`config/config.py:11`](../config/config.py#L11)). Real environment
   variables win over `.env`.
2. `load_config` ([`config/loader.py:86`](../config/loader.py#L86)) reads the system file, then the project file.
3. `_merge_dicts` ([`config/loader.py:75`](../config/loader.py#L75)) merges them **deeply**: a project that sets only
   `model.temperature` keeps the system's `model.name`. Lists are replaced, not joined.
4. If there are no `developer_instructions`, `AGENT.MD` supplies them ([`config/loader.py:110-113`](../config/loader.py#L110-L113)).
5. `Config(**config_dict)` checks everything.
6. `config.validate()` checks the two things Pydantic cannot: a key exists, and the folder exists.

On Windows the OS config folder is `C:\Users\<you>\AppData\Local\ai-agent\ai-agent`.

### Every setting

| Setting | Default | Used by |
|---|---|---|
| `model.name` | `MODEL`, else `mistralai/devstral-2512:free` | Each API call |
| `model.temperature` | 1 | **Nothing**: never sent (B14) |
| `model.context_window` | 256,000 | When to summarise |
| `cwd` | current folder | Tools, safety, hooks, MCP |
| `max_turns` | 100 | The loop |
| `approval` | `on-request` | Safety |
| `allowed_tools` | none, meaning all | Registry |
| `hooks_enabled`, `hooks` | false, empty | Hooks |
| `mcp_servers` | empty | MCP |
| `shell_environment` | remove `*KEY*`, `*TOKEN*`, `*SECRET*` | Shell tool |
| `data_dir` | the OS data folder | Memory, sessions |
| `developer_instructions` | from `AGENT.MD` | System prompt |
| `user_instructions` | none | System prompt |
| `debug` | false | **Nothing** |

And from the environment only: `API_KEY`, `BASE_URL`, `PROJECT_NAME`, `PROJECT_OBJECTIVE`,
`HOOK_LOG_PATH`.

### Who wins for the model name?
Highest first:
1. `/model <name>` while running
2. `[model] name` in the project's `config.toml`
3. the same in the system file
4. `MODEL` in the real environment
5. `MODEL` in `.env`
6. the built-in default

Verified: with both set, the TOML value beat `MODEL`. If changing `.env` seems to do nothing, look in the
TOML.

### Why secrets are properties
`api_key` and `base_url` are `@property` methods that read the environment ([`config/config.py:120-126`](../config/config.py#L120-L126)), not
fields. So `config.to_dict()` **does not contain the key**. It can be logged, or copied for a subagent,
without leaking. This is a small, thoughtful decision. Mention it.

---

## Part 3: Weak points

| # | Problem |
|---|---|
| B14 | `config.temperature` returns the model's *name*, and temperature is never sent |
| B28 | `AUTO_EDIT` is spelled `auto-edut`, so the correct spelling is rejected |
| B29 | A TOML error prints `Invalid TOML in {path}: {e}` literally: the `f` is missing |
| B30 | A broken config prints an error, then crashes again, because `config` was never set ([`main.py:326-329`](../main.py#L326-L329)) |
| B5 | `/approval` changes the config but not the running approval manager |
| | `validate` hides a method that Pydantic already has. Better: `check()` |
| | Unknown settings are ignored, so `max_turn = 5` silently does nothing. `model_config = ConfigDict(extra="forbid")` would catch it |

---

## Part 4: Change it yourself

### Add a setting, from start to finish
Example: limit the size of grep output.
1. **Declare it** in `Config` ([`config/config.py:94`](../config/config.py#L94)):
   ```python
   max_grep_lines: int = Field(500, ge=1, description="Most lines grep may return")
   ```
2. **Use it** in the tool: `self.config.max_grep_lines`.
3. **Show it** in `.ai-agent/config.example.toml`.
4. Nothing to do in `loader.py`. That is the benefit of `Config(**dict)`.

### Add a group of settings
Make a `BaseModel`, as `ModelConfig` does, then a field with `default_factory`. It becomes a
`[section]` in TOML.

**TOML catch:** simple keys must come **before** the first `[section]`. A `max_turns` written after
`[model]` becomes `model.max_turns` and is ignored.

### Make temperature work (tested)
1. [`config/config.py:148`](../config/config.py#L148): `@model_name.setter` becomes `@temperature.setter`.
2. [`client/llm_client.py:63`](../client/llm_client.py#L63): add `"temperature": self.config.temperature` to `kwargs`.

### Other changes

| I want to… | Where |
|---|---|
| A command-line option such as `--model` | `@click.option` in `main.py`, then `config.model_name = model` after loading |
| Read `AGENTS.md` in parent folders | `_get_agent_md_files`, [`config/loader.py:63`](../config/loader.py#L63): loop over `[cwd, *cwd.parents]` |
| Read `CLAUDE.md` as well | The same function: try several names |
| Keep one more variable away from the shell | `[shell_environment]` `exclude_patterns`. This **replaces** the default list, so repeat the defaults |

---

## Part 5: Interview questions

**Why TOML and not JSON or YAML?** Comments are allowed, it is hard to get wrong, and Python can read it.

**Why Pydantic and not a dictionary?** Types, defaults, limits and clear errors, all in one place. With a
dictionary, a typo fails far from its cause.

**How would you support profiles, such as "safe" and "fast"?** A `[profiles.<name>]` table, merged on top
with the existing `_merge_dicts`.

**Is a module-level `load_dotenv()` a good idea?** It is convenient, but importing a module now has a side
effect, which can surprise tests. Calling it in `main()` is cleaner.

## Recall check
1. Which wins: `MODEL` in `.env`, or `[model] name` in TOML?
2. Why is `api_key` a property?
3. Which settings do nothing today?
4. Which steps add a new setting?

<details><summary>Answers</summary>

1. TOML.
2. So it never appears when the config is dumped or copied.
3. `temperature` and `debug`.
4. Declare it in `Config`, use it, add it to the example file.
</details>
