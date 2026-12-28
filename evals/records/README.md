# Records of trials

One line of JSON for each trial, in `<harness>.<agent>.<model>.v<suite>.jsonl`. Only `evals/records.py` writes here.
A record holds numbers and hashes, but no prompt, path, user name or key. Drafts are not kept here.

`python -m evals.stats --compare OLD.jsonl NEW.jsonl` compares two files. It refuses what is not comparable. If a file
holds several runs, `--runs a,b` names the one of each side.
