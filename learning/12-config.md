# 12 · Config

**You will learn:** why settings have layers, where each setting in this repo comes from, who wins when two
disagree, and how to add one.

---

## Part 1: The idea

### Three kinds of setting

| Kind | Belongs in | Why |
|---|---|---|
| **Secrets**: API keys | A file git ignores, or the environment | Must never reach git |
| **Behaviour**: model, limits, modes, servers | A config file | Readable, and can be shared |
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
 .env ── project name and objective only
 exported API_KEY, BASE_URL, MODEL ── used only when the TOML files leave them out
```
1. `load_env_file()` runs when the module is imported ([`config/config.py:17`](../config/config.py#L17)). Real environment
   variables win over `.env`. It skips `API_KEY`, `BASE_URL` and `MODEL`: those belong in `config.toml`.
2. `load_config` ([`config/loader.py:86`](../config/loader.py#L86)) reads the system file, then the project file.
3. `_merge_dicts` ([`config/loader.py:75`](../config/loader.py#L75)) merges them **deeply**: a project that sets only
   `model.temperature` keeps the system's `model.name`. Lists are replaced, not joined.
4. If there are no `developer_instructions`, `AGENT.MD` or `AGENTS.md` supplies them ([`config/loader.py:110-113`](../config/loader.py#L110-L113)).
5. `Config(**config_dict)` checks everything.
6. `config.validate()` checks the two things Pydantic cannot: a key exists, and the folder exists.

On Windows the OS config folder is `C:\Users\<you>\AppData\Local\ai-agent\ai-agent`.

### Why `config.toml` holds the model, the URL and the key
Whoever downloads this repo has their own provider, model and key, and may not be a programmer. They should open
**one file**, fill in three lines and start:
```toml
[model]
name = "mistralai/devstral-2512:free"
base_url = "https://openrouter.ai/api/v1"
api_key = "your-key"
```
The model name was designed this way from the first config commit (`2e6e7bb`, 10 Dec 2026). Then `3b3ccba` (13 Dec)
made `.env` the main place for it. The URL and the key came from the environment in both. Since 17 Dec 2026 all three
live in `config.toml`, and `.env` keeps only the project name and objective.

### Every setting

| Setting | Default | Used by |
|---|---|---|
| `model.name` | exported `MODEL`, else `mistralai/devstral-2512:free` | Each API call |
| `model.base_url` | exported `BASE_URL`, else OpenAI's address | The API client |
| `model.api_key` | exported `API_KEY`, else start-up stops with a message | The API client |
| `model.temperature` | 1 | Each API call, **if you set it** |
| `model.context_window` | 256,000 | When to summarise |
| `cwd` | current folder | Tools, safety, hooks, MCP |
| `plan_mode` | false | Start in plan mode, as with `--plan` |
| `final_check` | false | Somebody else tries the work before it counts as done. `/check on` switches it on |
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
| `checks` | found from the project files | Commands that test this project. Named in the prompt, and when a proof is missing |
| `trace` | true | Writes every run to `data_dir/traces`, so a failure can be explained afterwards |

And from `.env` or the environment only: `PROJECT_NAME`, `PROJECT_OBJECTIVE`, `HOOK_LOG_PATH`.

### Who wins for the model, the URL and the key?
Highest first:
1. `/model <name>` while running (the name only)
2. `[model]` in the project's `.ai-agent/config.toml`
3. `[model]` in the system file
4. `MODEL`, `BASE_URL`, `API_KEY` exported in the shell
5. the built-in default (the name only)

`.env` is not in the list: these three names are ignored there. Each setting is decided on its own, so the key can
come from the system file and the model from the project.

**With `--cwd`**, the project file is the one in *that* folder. Put the key in the system file if you use the agent in
many folders.

### Keeping the key out of sight
The key is declared with `Field(None, repr=False, exclude=True)` ([`config/config.py:31`](../config/config.py#L31)). So neither
`print(config)` nor `config.to_dict()` **contains the key**, and both can be logged without leaking. A subagent still
gets it, because `model_copy` copies every field. This is a small, thoughtful decision. Mention it.

`config.api_key` and `config.base_url` are `@property` methods ([`config/config.py:154-160`](../config/config.py#L154-L160)): the TOML value
first, then the exported variable. The rest of the code never needs to know which one it was.

The file itself is protected in two ways: git ignores it, and `grep` skips it when the agent searches a folder.

---

## Part 3: Weak points

1. `validate` hides a method that Pydantic already has. A better name would be `check()`.
2. Unknown settings are ignored, so `max_turn = 5` silently does nothing. `model_config =
   ConfigDict(extra="forbid")` would catch it.
3. `debug` is declared and never used.

### Fixed on 15 Dec 2026
| # | What was wrong |
|---|---|
| B5 | `/approval` changed the config but not the running approval manager |
| B14 | `config.temperature` returned the model's *name*, and temperature was never sent |
| B28 | `AUTO_EDIT` was spelled `auto-edut`, so the correct spelling was rejected |
| B29 | A TOML error printed `Invalid TOML in {path}: {e}` literally: the `f` was missing |
| B30 | After a configuration error, the program crashed a second time |
| B45 | A relative `--cwd` confused the safety check. `cwd` is now always absolute ([`config/config.py:149`](../config/config.py#L149)) |

---

## Part 4: Change it yourself

### Add a setting, from start to finish
Example: make the limit of `grep` (now fixed at 500 matches) adjustable.
1. **Declare it** in `Config` ([`config/config.py:120`](../config/config.py#L120)):
   ```python
   max_grep_lines: int = Field(500, ge=1, description="Most lines grep may return")
   ```
2. **Use it** in the tool: `self.config.max_grep_lines` in place of `self.MAX_MATCHES`.
3. **Show it** in `.ai-agent/config.example.toml`.
4. Nothing to do in `loader.py`. That is the benefit of `Config(**dict)`.

### Add a group of settings
Make a `BaseModel`, as `ModelConfig` does, then a field with `default_factory`. It becomes a
`[section]` in TOML.

**TOML catch:** simple keys must come **before** the first `[section]`. A `max_turns` written after
`[model]` becomes `model.max_turns` and is ignored.

### Other changes

| I want to… | Where |
|---|---|
| A command-line option such as `--model` | `@click.option` in `main.py`, then `config.model_name = model` after loading |
| Read `AGENTS.md` in parent folders | `_get_agent_md_files`, [`config/loader.py:64`](../config/loader.py#L64): loop over `[cwd, *cwd.parents]` |
| Read `CLAUDE.md` as well | The same function: try several names |
| Keep one more variable away from the shell | `[shell_environment]` `exclude_patterns`. This **replaces** the default list, so repeat the defaults |

---

## Part 5: Interview questions

**Why TOML and not JSON or YAML?** Comments are allowed, it is hard to get wrong, and Python can read it.

**Why Pydantic and not a dictionary?** Types, defaults, limits and clear errors, all in one place. With a
dictionary, a typo fails far from its cause.

**How would you support profiles, such as "safe" and "fast"?** A `[profiles.<name>]` table, merged on top
with the existing `_merge_dicts`.

**Why may the key sit in `config.toml`? Are secrets not for the environment?** The rule that matters is: never in git.
The file is ignored by git, as `.env` was, so it is no less safe, and a user has one file to edit. On a server or in
CI, where nobody edits files, export `API_KEY` instead. That still works.

**Is loading `.env` at import time a good idea?** It is convenient, but importing a module now has a side
effect, which can surprise tests. Calling it in `main()` is cleaner.

## Recall check
1. Which wins: an exported `MODEL`, or `[model] name` in TOML? And `MODEL` in `.env`?
2. How does the key stay out of a printed config?
3. Which setting does nothing?
4. Which steps add a new setting?

<details><summary>Answers</summary>

1. TOML. In `.env` it is ignored.
2. The field has `repr=False` and `exclude=True`.
3. `debug`.
4. Declare it in `Config`, use it, add it to the example file.
</details>
