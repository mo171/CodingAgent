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
