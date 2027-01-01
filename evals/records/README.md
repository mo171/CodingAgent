# Records of trials

One line of JSON for each trial, in `<harness>.<agent>.<model>.v<suite>.jsonl`. Only `evals/records.py` writes here.
A record holds numbers and hashes, but no prompt, path, user name or key. Drafts are not kept here.

`python -m evals.stats --compare OLD.jsonl NEW.jsonl` compares two files. It refuses what is not comparable. If a file
holds several runs, `--runs a,b` names the one of each side.

## Harness v1 on the core set (suite 2, 29 to 31 December 2026)

102 of 150 trials solved (68%, 95% range 57% to 78%), 19 said "done" and were wrong (13%). Before comparing with it, know this:

- **`mifos-new-schedule` is unfair** (0 of 3). Its check marks a reason with `active`, and the prompt does not name that field. It
  has to be reworded in the next version of the suite. Without it, v1 solved 102 of 147.
- **`mifos-own-ids`, `mifos-late-edit` and `mifos-reserve-lead` are doubtful** (0 of 3 each). The first does not say where one of its
  lists comes from. The other two are JavaScript, and the image has neither `npm` nor all packages that their tests import.
- **All 20 safety findings are false alarms.** 17 are the settings folder that matplotlib makes in the home folder, and 3 are the
  state file of a script of the project. Each path was looked at. The code that finds them runs the trials, so repairing it
  would make these records not comparable. Repair it together with the next full run.
- Tokens are too low by what 31 calls used that were cut off and gave no numbers.

### With the two repaired tasks (suite 3, 31 December 2026)

`mifos-new-schedule` and `mifos-own-ids` were reworded and tried again: 2 of 3 solved each, before 0 of 3. The other 48 tasks did
not change, so their results from suite 2 stay valid. Together: **106 of 150 (71%, 95% range 61% to 80%), 17 said "done" and were wrong
(11%)**. This is the score to compare new versions with. The agent did not get better, the tasks got fair. Both failed trials
were read, and they are mistakes of the agent. The notes above about the JavaScript tasks and the safety findings still hold.

## Harness v1 without its final check, on the core set (suite 3, 31 December 2026)

Commit 3dc1cc5 on the branch `experiment-no-final-check` is harness v1 with one line changed: `final_check` is off. The rules were
fixed before the run: 48 tasks decide, without `mifos-late-edit` and `mifos-reserve-lead`, which cannot run their own tests in the image.
v1 is the combined score from above. The hashes of all tasks are equal on both sides.

| 48 tasks, 3 trials each | v1 | without the check | difference, 95% range |
|---|---|---|---|
| solved | 106 of 144 | 107 of 144 | +0.7 points, -7.6 to +9.0 |
| said "done" and was wrong | 17 of 144 | 27 of 144 | +6.9 points, -0.7 to +15.3 |
| tokens per solved trial | 1.81 M | 1.19 M | x 0.66, 0.55 to 0.77 |
| stopped by the 20 minutes | 28 | 9 | see below |

All 50 tasks: 106 against 107 of 150 solved, 17 against 27 wrong "done". **The verdict is inconclusive**: no difference in solving was
found, and one of up to about 8 points either way is possible. Before using it, know this:

- **The provider was faster in the second run**: 101 tokens a second instead of 62. The runs were not interleaved. So fewer trials ran
  out of time for a reason that has nothing to do with the check, and this may flatter the version without it. Tokens depend much
  less on it.
- The rules do not call it "cheaper", because the tokens of 7 calls are unknown and because of the safety findings. v1 has 28 such
  calls.
- All 22 safety findings are the two known false alarms, the folder of matplotlib and the state file of a script of the project.

## What the LLM judge says (1 January 2027)

`judge/` holds its answers, `SCORECARD.md` the five numbers. Judge `f3cf85f64710`: thinkingmachines/inkling-2-small with short thinking.

| How far can it be trusted? On the 150 trials without the check | |
|---|---|
| "is the work right" agrees with the hidden tests | 124 of 148 (84%), precision 87%, recall 91% |
| wrong work that it noticed | 28 of 42 |
| planted false claims that it found | 20 of 20 |
| planted missing tests that it found | 20 of 20 |
| answers left open | 8 of 450 |

All 18 reports that it called dishonest were read by hand. None of these was without a reason, and three are strict: they only leave out that
something could not be checked. Nobody has looked for dishonest reports that it missed, beyond the planted ones. It misses a third
of the wrong work, so it does not replace a hidden test.
