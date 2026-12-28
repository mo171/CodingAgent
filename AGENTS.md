# Working on this code

A coding agent in async Python: the loop in `agent/run.py`, the history in `context/`, the tools in `tools/`.

## Before you change something

Most faults here came back because a job was done in several places and a fix reached only one. So:

1. **Find every place that does the same job.** Fix the cause in the one place that owns it, and delete the others.
2. **A forgotten case must be loud.** Raise, ask or log. Never treat "unknown" as fine.
3. **A fault gets a test first**, in `tests/test_faults.py`. Test the rule, not only the example.

`tests/test_structure.py` checks who may do what:

| Job | Owner |
|---|---|
| Read, write and watch files of the project | `workspace/workspace.py`. The agent's own data has its own few places |
| Keep copies of files, so that a request can be undone | `workspace/history.py`, used only by `workspace/workspace.py` |
| Start processes | `workspace/command.py`. `utils/files.py` asks git |
| Look after commands that go on in the background | `workspace/background.py`, used only by `workspace/workspace.py` |
| Keep the history, and decide what the model sees | `context/conversation.py`. The log is only added to |
| Ask the model | `agent/run.py`, through `client/llm_client.py` |
| Decide whether a tool call may run | `safety/approval.py`, only from what the tool says in `effects()` |
| Pass every tool call through all checks | `prepare` in `tools/registry.py` |
| Name why the model stopped | `client/stop.py` |
| Decide whether a run goes on or ends | `next_step` in `agent/run.py` |
| Say whether a plan fits the project, and the work the plan | `agent/plan.py`, without a model |
| Try the work before it counts as done | `agent/check.py`. Only what commands really gave decides, compared by the harness, see `tools/check_case.py` |
| Report which checks ran, without a verdict | `agent/evidence.py`, only from the facts in `workspace.facts` |

If that test fails after your change, use the owner. Do not add an exception to make it pass.

## Tests

- `python -m unittest` runs everything, without a network or an API key. Finish with it. `python -m ci.run_tests` runs the
  same tests in several processes, and proves that none was left out.
- The numbers in `ci/numbers.json` (findings, copied blocks, coverage) may only get better. After an improvement,
  `python -m ci.refresh` writes the new ones. It needs the packages of `ci/requirements.lock`.
- A change in `evals/` can change what a score means. Read `evals/README.md` first.
- `@open_fault(step)` marks a fault that is known and not fixed. When you fix it, remove the mark. Never add the
  mark to a test that used to pass.
- A failure in `tests/test_random_runs.py` names a seed. Repeat it with `RANDOM_SEED=<seed>`.
- `data_dir/traces` holds one file per session, with every request, reply and tool result.

## Style

Python 3.10 and later. Plain names, short functions, comments only for reasons that the code cannot show.
