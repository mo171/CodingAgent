# Monitoring in Langfuse

Shows live in Langfuse what the agent does: each model call, each tool call, each sub-agent and the final check, as a tree.
It only reads files that are written anyway. So a trial does not notice whether this runs, and nothing is lost if
Langfuse is down: what could not be sent waits in a local queue.

## Set up once

1. In Langfuse: open the project, Settings, API Keys, create a key.
2. Write the three lines into `.env` in the folder of the project. Environment variables with these names win over the file.

   ```
   LANGFUSE_PUBLIC_KEY=pk-lf-...
   LANGFUSE_SECRET_KEY=sk-lf-...
   LANGFUSE_BASE_URL=https://cloud.langfuse.com
   ```

   The address is the one in your browser: `https://us.cloud.langfuse.com` for the US.
3. Git ignores this file. `--check` says so if it ever does not.

```
python -m evals.monitor --check            # is the key right? Shows project and region
python -m evals.monitor --setup            # creates the scores and the lists of labels
python -m evals.monitor --sync-datasets    # tasks in git to datasets. First with --dry-run
```

Sync the datasets **before** a run: a trace cannot be linked to its task afterwards. A trial whose task is not known in
Langfuse waits, and the program says so. `--unlinked` sends it without the link.

## Every day

| Command | What it does |
|---|---|
| `--watch` | sends what happens, until Ctrl+C. Start and stop it whenever you like |
| `--once` | sends what is there now, then stops |
| `--status` | what was sent, what waits, how much of the month is used |
| `--estimate [--run NAME]` | units that the runs on this computer use |
| `--plan 20 3` | units of 20 tasks with 3 trials, from the trials that are here |
| `--send-scores [--run NAME]` | after a run was judged again, or read by the LLM judge: replaces the scores that changed. A score that no longer applies, such as "solve was reported" of a trial that is not solved any more, stays there |
| `--retry-refused` | sends again what Langfuse refused, after the reason was repaired |
| `--import-labels evals/labels.jsonl` | brings your labels back into a file. Do it every month: the free plan shows 30 days |

## What is sent, and what is not

- Only this project (`codingagent`, `codingagent-windows`), `mcp-mifosx` and `DevoGraph`. The list is in `privacy.py`, at one place. Any other
  project, or none, is refused with a message.
- Held-back tasks: only their scores, under a hash instead of the name. No prompt, no step.
- Keys, passwords and tokens are replaced by `[secret]`, your home folder by `~`, your user name by `[user]`,
  e-mail addresses by `[email]`. This looks for known forms, telling names such as `password = ...`, login headers and
  cookies, and the keys that are set up on this computer. **A secret without a known form and without a telling name is not
  found.**
- A text above 20,000 characters keeps its beginning and end. `local_file` and `full_text_sha256` in the metadata say where
  the whole text is.
- Of each request only the messages that are new since the last call, and the number and hash of all.

## Reading a trial

- The first step, `agent`, comes last, because only the end of a trial says whether it counts. Until then its children show
  without it.
- A trial that the provider or Docker broke has the tag `infrastructure`, is an error, has no scores, and its first step
  belongs to no experiment. Its other steps were sent before that was known and still carry the name of the experiment.
- `time: exact` comes from the trace of our agent. `time: estimated` means that the agent writes no trace: then the time
  runs from the reply that asked for the tool to the next request, and nobody knows whether the tool succeeded.
- Tools that ran side by side all end when the slowest one has ended. Their duration is exact, their place is not.
- One experiment for each trial number, because Langfuse takes one trace per task in an experiment.

## Normal sessions

A trace does not say in which project it was made, and by default the sessions of **all** your projects are in one folder.
That folder is refused: a private project would be sent under the name of another one. So give the project a folder of its
own, once, at the top of its `.ai-agent/config.toml`:

```
data_dir = ".ai-agent/data"
```

Memory, saved sessions and checkpoints of this project are then kept there as well; what is in the old folder stays there.
Then:

```
python -m evals.monitor --watch --follow .ai-agent/data/traces --project codingagent
```

Only sessions that begin afterwards are sent. `--old-sessions` also sends those that are already there.

## The free plan

50,000 units a month: traces + steps + scores. The program counts for itself, warns at 80%, and stops sending steps at 45,000
(`--limit`). They stay in the queue and go when there is room, for example next month. Scores always go. Units that something
else sends into the same Langfuse organization are not in this count.

## If something goes wrong

| What | What happens |
|---|---|
| Langfuse is down, slow or limits us | it waits, looks what has arrived, and sends only what is missing |
| The key is wrong | it says so, and tries again every minute |
| A step is refused for good | it goes to `evals/results/monitor/refused.jsonl`, the others go on |
| Two are started at once | the second one stops |
| It is killed | the next start continues, and sends nothing twice that was acknowledged |

Why it looks first: Langfuse shows a step twice if the same step comes again after a while, although the ids are equal.
Tried on 28 December 2026: twice within a second was shown once, a third time 45 seconds later was shown as a second step.

## Trying it without Langfuse

```
python -m evals.monitor.fake_server
```

It prints the three lines for the keys, and then a tree of all that arrives.

## Files

| File | Job |
|---|---|
| `lines.py` | read files that still grow |
| `calls.py` | sort the model calls into conversations |
| `traces.py` | find exact tool calls in the traces, and which model call asked for them |
| `trial.py`, `sessions.py` | a trial, and a normal session, as a tree |
| `spans.py` | the form that Langfuse wants, and the ids. `get_trace_id(meta)` gives the trace of a trial |
| `privacy.py` | the only way out: projects, held-back tasks, secrets, length |
| `outbox.py`, `sender.py`, `api.py` | the queue, its emptying, HTTP |
| `watch.py` | look again and again |
| `scores.py`, `score_configs.json`, `labels.py`, `datasets.py`, `units.py` | scores, labels, tasks, budget |
