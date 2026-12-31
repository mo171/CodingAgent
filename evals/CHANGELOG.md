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

## 2

- What changed: The datasets are complete: 29 more core tasks (15 Mifos, 14 DevoGraph), 12 behaviour, 10 subagents, 10 approach,
  5 more held-back and 3 windows tasks. New image `devograph`. A task can start with a change (`start.patch`). The older
  held-back tasks have separate requirements now. Each record also says how the agent worked (`observed`).
- Why: 21 core tasks from two projects cannot show a difference of about 12 points, and a score alone does not say why a version
  is better. The new sets show whether the agent stops when it must, chooses its tools and helpers well, and changes its way.
- Trace that caused it: The draft runs of version 1 of the suite: 5 of 6 tasks were solved, so the tasks were too easy to show
  an improvement.
- Expected effect: None on the agent. Harness v1 solved 7 of the 10 new core tasks that it tried in a draft, once each.
- Affected tasks: all
- Old scores no longer comparable: None that count. With version 1 only drafts were run. The image files and the code that
  starts a trial changed, so also the older tasks have to be run anew.

## 3

- What changed: The prompts of `mifos-new-schedule` and `mifos-own-ids` now show the form in which Fineract sends the reasons and
  the charges, and the second says where the closure reasons come from. Checks, fixes, images and all other tasks are the same.
- Why: The checks used field names that neither the prompt nor the project showed. So a right solution could fail by a guess.
- Trace that caused it: All three trials of `mifos-new-schedule` in the run v1-core looked for `isActive`, and the check sends
  `active`. In `mifos-own-ids`, trials 2 and 3 compared `chargeAppliesTo` with 2 and asked for reasons at an address that does not exist.
- Expected effect: None on the agent. Both tasks can be solved now, which v1 never did in version 2 (0 of 3 each).
- Affected tasks: mifos-new-schedule, mifos-own-ids
- Old scores no longer comparable: Those of version 2 for these two tasks. All others stay comparable.
