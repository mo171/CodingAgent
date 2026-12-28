# Changes of the eval suite

One entry for each version in `suite.lock`. `python -m evals.suite --check` refuses a version without a filled entry.
"Affected tasks" are names of tasks or datasets, or `all`, or `none`.

## 1

- What changed: This is the first suite with a lock. The prompt, settings, image, extra files, hidden check, requirements
  and reference fix of each task are hashed, and so are the shared check helpers, the judge, the images, the rubrics,
  the budget and the code that runs a trial.
- Why: Until now one number, `EDITION` in `run_tasks.py`, was raised by hand, and a result did not say which version of a
  task it came from. So nobody could tell whether two scores may be compared.
- Trace that caused it: none. No single run led to this, but the missing hashes in all old results did.
- Expected effect: None on the agent. Scores of the same version can be compared, and scores of different versions only for
  the tasks that did not change.
- Affected tasks: all
- Old scores no longer comparable: All results of `EDITION` 1 and 2. They ran natively on Windows, without sub-agents, and
  hold no hash of the task. They stay in `evals/results/tasks` as history.
