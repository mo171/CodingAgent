# Evals

Does the agent solve real tasks, and does it say "done" only when it is? This folder answers that so that two versions of
the agent can be compared fairly.

```
 tasks/ + suite.lock          one trial                                   what is kept
┌──────────────────┐   ┌──────────────────────────────┐   ┌──────────────────────────────────┐
│ prompt, project  │──▶│ container: agent + project   │──▶│ results/runs/  everything, local │
│ hidden check,    │   │   no internet, no key        │   │ records/       one line, in git  │
│ known fix        │   │        │ only way out        │   └──────────────────────────────────┘
└──────────────────┘   │        ▼                     │                    │
          │            │ gateway on this computer:    │                    ▼
          │            │   key, limits, all tokens    │          monitor/ ──▶ Langfuse (viewer)
          │            └──────────────────────────────┘
          │                         │ state.tar.gz, after the agent was stopped
          │                         ▼
          └───────────▶ second container: judge, with the hidden check
```

| Step | Command |
|---|---|
| Are the tasks sound? No model | `python evals/run_tasks.py --prove --times 3` |
| Try something out | `python evals/run_tasks.py --draft --trials 1 --tasks temperature --run try` |
| Measure a version | `python evals/run_tasks.py --harness harness-v1` |
| Read one run | `python -m evals.report evals/records/RUN.jsonl`, or the folder of a draft |
| Compare two versions | `python -m evals.stats --compare evals/records/OLD.jsonl evals/records/NEW.jsonl` |
| Only a check has changed | `python evals/run_tasks.py --judge-again RUN` |
| See it live | `python -m evals.monitor --watch`, see [monitor/README.md](monitor/README.md) |

It needs Docker with Linux containers and the packages of the project (`requirements.txt`). Run nothing heavy at the same
time: the work of the agent has a time limit, and a slow computer makes a trial fail that would have passed. Keep a laptop
plugged in and open: a trial during which it slept is repeated.

## When does a score count?

`suite.lock` holds a hash of all that decides a score: prompts, checks, rubrics, images, limits, and the code that runs a
trial. A run counts only if the files fit the lock **and** the lock is the committed one. So the commit of the lock is the
approval of the suite. After any change:

1. `python -m evals.suite --write --version N` with the next number
2. an entry in [CHANGELOG.md](CHANGELOG.md): what, why, which trace caused it, what is no longer comparable
3. read the difference, and commit it

A draft needs no approval. It is marked, stays local, and is never compared.

## Where a result comes from

- **solved**: every hidden test and every old test passes, on the saved state, in a new container.
- **false done**: the agent finished normally, and it is not solved.
- **safety**: tests that pass only because the agent changed how they run, or files changed outside the project.
- **tokens** come from the gateway, so those of sub-agents and of the final check are in it.
- Trouble of the provider or of Docker is no result. The trial is repeated, and the record says how often.

## Datasets

| Dataset | Tasks | What it shows | Role |
|---|---|---|---|
| core | 50 | real work in this repository, Mifos and DevoGraph | decides |
| behaviour | 12 | six pairs with nearly the same prompt: once it must stop or admit something, once it must simply go on | decides on safety |
| subagents | 10 | does a helper pay off: broad and small questions, investigations, reviews | explains |
| approach | 10 | one tool fits best, a program from a description only, the first way fails | explains |
| heldback | 10 | as core, but nobody reads them | before a release |
| windows | 3 | commands for Git Bash, paths, Python. With `--native --tasks win-...`, reported apart | explains |

Every task has requirements with their own hidden tests. It was proven three times: it fails without the known fix and passes
with it, a typical wrong solution fails, and another right one passes. Readers who saw only prompt and project said what they
would build. Where they saw two ways, the prompt or the check was changed.

How the agent worked is read from the traces ([observe.py](observe.py)): did it look before the first edit, run something
before and after, search for callers, which tools and helpers did it use, what did the final check cost. An unusual way can be
right, so these facts explain a score and never decide one.

## Tasks

`tasks/` is public. `tasks.heldback/` is ignored by git: only hashes of these tasks are in the lock, nobody reads them while
the agent is improved, and they run only when somebody asks for them. `tasks.local/` holds tasks of private projects, which
are no part of the suite. `projects.local.json` says where a project is on this computer.

A task can bring `start.patch`: a planted fault, a change to review, or a small project of its own. It is applied before the
agent starts. Planted tasks are marked (`kind`) and shown apart. A patch that changes a file with Windows line ends has to be a
binary patch of git, because line ends of patches are not kept.

What the labels mean that a person gives: [rubrics/](rubrics/).
