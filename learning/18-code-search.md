# 18 · Code search

An agent is only as good as the code it has read. This course shows how the agent finds the right files in a
project it has never seen, and how each part was tested before it was kept.

**You will learn:** why plain `grep` fails a model, how ranking works, what a syntax tree adds, what the SQLite index
is for, how to score a search, and why there is no vector database here.

> Numbers were measured on 19 Dec 2026, on this repository, and on the commits of four real projects (this one is one of them).

---

## Part 1: The problem

You ask: *"Where do we stop the agent from repeating itself?"* The model does not know the name, so it guesses:
`grep("loop|repeat|retry")`. That gives 90 matches in 21 Python files. There are two ways to get this wrong:

| Mistake | Cost |
|---|---|
| The right file is missing (low **recall**) | The model concludes that the code does not exist |
| The right file is one of many (low **precision**) | The model reads the others too. They cost tokens on every later turn, and distract |

If three files matter and you show five, two are waste. So every idea here was scored on both.

**The first lesson:** we first built a separate tool, `search_code`, for questions in plain words. In seven test prompts, a real
model never called it. It always used `grep`, which it knows from training. Its choice was fine: our `grep` answered
in folder order, with no hint about what mattered. So the fix was not a better prompt. It was a better `grep`.

---

## Part 2: The map

```
                        the model
     ┌──────────┬──────────┼────────────┬──────────────┐
   grep        glob    read_file    code_outline   search_code        edit / write_file
     │          │       (symbol)        │              │                     │
     │          │          │            └──────┬───────┘              "who uses this?"
     │          │          │                   ▼                             │
     │          │          │            codeindex/ ── SQLite file            │
     │          │          │            (kept up to date)                    │
     ▼          ▼          ▼                   ▼                             ▼
  utils/files.py: which files belong to the project?      codeindex/parser.py: syntax trees
```

| File | Its one job |
|---|---|
| [`utils/files.py`](../utils/files.py) | List the files of a project as git sees them, and say what kind each one is |
| [`tools/search/ranking.py`](../tools/search/ranking.py) | Give every matching file a score |
| [`tools/search/report.py`](../tools/search/report.py) | Turn scored files into a short text |
| [`tools/search/outline.py`](../tools/search/outline.py) | The classes and functions of one file, as text |
| [`tools/search/usages.py`](../tools/search/usages.py) | After an edit: who uses what changed? |
| [`tools/search/imports.py`](../tools/search/imports.py) | Which file imports which? |
| [`codeindex/languages.py`](../codeindex/languages.py) | How 12 languages write their definitions |
| [`codeindex/parser.py`](../codeindex/parser.py) | Source text to symbols and searchable pieces |
| [`codeindex/store.py`](../codeindex/store.py) | The tables |
| [`codeindex/indexer.py`](../codeindex/indexer.py) | Compare with the disk, update what changed |
| [`codeindex/search.py`](../codeindex/search.py) | Keyword search in the index |

**Live or stored?** `grep`, `glob`, `read_file` and the note after an edit read the files themselves, so they cannot be out of date.
Only `code_outline` for folders and `search_code` use the index. If it breaks, everything else still works.

---

## Part 3: One search, step by step

`grep(pattern="loop|repeat|retry", glob="*.py")` on this repository:

**1. List.** Git names the files, so `.gitignore` is respected. Without git, all folders except caches are walked.

**2. Split.** `|` separates three guesses, so there are three terms. `(a|b)c` or `[|]` is left whole, because splitting it would
change its meaning.

**3. Match.** Every line of every file. Nothing stops after the first 500 hits: that once hid a whole frontend, because the backend
came first in the alphabet.

**4. Score.** For every file and every term:

```
weight × count × 3 / (count + slowdown)      how often it appears
+ weight × 2    if the path has the word      context/loop_detector.py
+ weight × 1    if it defines that name       class LoopDetector
────────────────────────────────────────
× kind          code 1.0 · tests 0.7 · settings 0.6 · docs 0.4 · data 0.3 · generated 0.1
```

The first line is **BM25**, the classic formula of search engines. Three ideas are in it:

| Idea | In the formula | Why |
|---|---|---|
| Rare words say more | `weight` = log(1 + files without it / files with it) | A word that is everywhere helps nobody |
| Repetition fades | `count / (count + slowdown)` | 30 matches are not 30 times better than one |
| Long files match by chance | `slowdown` grows with the length | Otherwise the largest file always wins |

**5. Cut.** Files with at least 65% of the best score are shown, eight at most. The others are named or counted, **never dropped
silently**. With few matches everything is shown.

**6. Show.** The parser finds the function around each match:

```
90 matches in 21 files (ignoring case). Best 2 shown, the others listed below

context/loop_detector.py
  5-49  class LoopDetector
     5| class LoopDetector:
  27-46  method LoopDetector.check_for_loop
    31| if len(self._history) >= self.max_exact_repeats:
    34| return f"Same action repeated {self.max_exact_repeats} times"
  ...
Also matched (lines): tools/search/ranking.py (2), client/llm_client.py (5), tests/test_grep.py (15), ...
```
That is 524 tokens. The same question took 4,667 before, with the right file in ninth place. (That search also covered files other
than Python.)

**7. Read.** `read_file("context/loop_detector.py", symbol="LoopDetector.check_for_loop")` returns lines 27 to 46 and nothing else.
In real commits, the functions that changed held 38% of the tokens of their files.

---

## Part 4: Syntax trees

A regular expression sees characters. A **syntax tree** sees that `check_for_loop` is a method, inside a class, from line 27 to 46.

```
def check(self):        function_definition
    return 1     ──▶      name: check
                          parameters: (self)
                          body: return_statement
```

`tree-sitter` builds these trees for many languages with one interface, and copes with code that is half written. For each
language, [`codeindex/languages.py`](../codeindex/languages.py) holds only the names of the nodes that define something. A new
language is one package and one entry.

**What it does not know:** types. Two methods named `run` look the same to it. A language server could tell them apart, but needs
one program per language, installed and started. That limit matters in Part 6.

---

## Part 5: The index

**Why SQLite?** It is one file, needs no server, ships with Python, and contains a search engine called FTS5. A vector database would
answer another question ("what means something similar?"), and Part 7 shows how well that worked.

| Table | One row per |
|---|---|
| `files` | file, with size, time and hash |
| `symbols` | class, function or method |
| `chunks`, `chunk_text` | searchable piece, usually one function |

**Never stale:** before each use, sizes and times are compared with the disk. Changed files are parsed again, deleted ones removed.
For this repository (87 files, 840 symbols, 1.2 MB) the first build takes 0.3 s and a check 0.05 s.

**Names are split:** `getUserName` is also stored as `get user name`. Without that, the question "user name" would never find it.

**Privacy:** the index holds a copy of your code. It stays on your computer, in the data folder. Settings files and `.env` are never
stored. `[code_index] enabled = false` turns it off, together with the two tools that need it.

---

## Part 6: Who uses this?

Changing a function can break its callers. In up to 400 commits of each of the four projects, 54% of the changed signatures were used in
other files, and in half of those cases the same commit changed one of these files too.

The plan was one more tool, `code_impact`. Measuring first changed it. The tests of this repository run under a tracer, which
writes down who really calls whom ([`evals/run_usages.py`](../evals/run_usages.py)):

| The name is defined in | Method | Callers found | Named files that are callers |
|---|---|---|---|
| one file (4 of 5 names) | `grep` for the name | 0.99 | 0.82 |
| one file | + imports | 0.98 | 0.86 |
| several files | `grep` for the name | 1.00 | **0.17** |
| several files | + imports | 0.90 | **0.70** |

For most names, `grep` is enough. So there is no new tool to pay for and to forget. Instead, **the result of an edit says it**, only when a
signature changes or a name disappears:

```
Edited context/loop_detector.py: replaced 1 occurrence(s)

LoopDetector.check_for_loop: signature changed. Used in 1 file. Check that they still fit:
agent/agent.py
   168| loop_detection_error = self.session.loop_detector.check_for_loop()
Same name, but without importing this file: tests/test_codesearch.py, tests/test_grep.py
```

`agent.py` never imports the detector. It imports `session.py`, which does. That is why **two import steps** count as connected. One
step misses half of the callers when several files define the name. Many steps connect everything with everything.

**Limits:** imports are followed for Python, JavaScript and TypeScript. Other languages go by name. Code that is reached through a
string, such as a tool looked up by name, is not found.

---

## Part 7: Why there are no vectors

An **embedding** turns text into a list of numbers, so that texts with a similar meaning are close. It promises to find "stop repeating" when
the code says "loop". We tested `minishlab/blink-code-16M-int8` (16 MB, made for code) on 212 real commits.

The decision rule was fixed before: the F0.5 score on the held-back half must rise by at least 0.03.

| Order of the files, same number shown | F0.5 | Change |
|---|---|---|
| `grep` | 0.303 | |
| `grep`, reordered with vectors | 0.310 | +0.007 |
| `grep` plus files found by vectors | 0.306 | +0.003 |
| Vectors alone | 0.207 | -0.095 |

Speed was no problem: 27,370 pieces took half a second. They simply did not add enough, so they were left out.

**The trap.** At first, reordering looked like a success: +0.035. But that version also showed fewer files, about one instead of four. Plain `grep`
with the same cut gained +0.044. The vectors had added nothing, and a needed file was shown in 48% of the cases instead of 70%.
*Change one thing at a time, and look at more than one number.*

**What speaks for vectors:** on our 30 questions in plain words, they took `search_code` from 23 to 26 right answers. But models ask `grep`.
If `search_code` turns out to be used, this is the first thing to try again.

---

## Part 8: How it is scored

| Script | Question | Needs a model? |
|---|---|---|
| [`evals/run_commits.py`](../evals/run_commits.py) | Does `grep` show the files that a real commit changed? | no |
| [`evals/run_code_search.py`](../evals/run_code_search.py) | 30 questions about this repository | no |
| [`evals/run_usages.py`](../evals/run_usages.py) | Are the named files the real callers? | no |
| [`evals/run_tool_choice.py`](../evals/run_tool_choice.py) | Does a real model use the tools well? | yes |

**Commits as an exam:** the message is the request, the changed files are the answer. Go back to the state before the commit, search for
the words of the message, compare. You get hundreds of tasks for free, and nobody wrote them to make the tool look good.

**Two halves:** the ranking was adjusted on one half and judged on the other. Otherwise you only learn the exam by heart.

**F0.5** puts precision and recall in one number, where precision counts more.

| On the 105 held-back commits | Before | After |
|---|---|---|
| A needed file is shown | 21% | 70% |
| Shown files that were needed | about 5% | 31% |
| Needed files that were shown | 13% | 46% |

"Before" counts the first five files of the old output. The numbers look low because commit messages are vague, and a commit does not change
every file one had to read. Use them to compare versions, not as a school grade.

**Still open:** the new `grep` has not been judged with a real model yet. Until `run_tool_choice.py` has run, "the agent works better" is an
expectation, not a result.

---

## Part 9: Change it

| I want to… | Where |
|---|---|
| Add a language | `LANGUAGES` in [`codeindex/languages.py`](../codeindex/languages.py), the package in `requirements.txt`, a case in `tests/test_codeindex.py` |
| Change what counts in the ranking | The constants at the top of [`tools/search/ranking.py`](../tools/search/ranking.py). Then run `evals/run_commits.py` |
| Show more or fewer files | `SHARE_OF_BEST` and `SHOWN_FILES` in [`tools/search/report.py`](../tools/search/report.py) |
| Treat a file type as generated or secret | `_KINDS` in [`utils/files.py`](../utils/files.py) |
| Teach the edit note more imports | [`tools/search/imports.py`](../tools/search/imports.py) |

## Part 10: Interview questions

**Why not a vector database?** Because it was tested and did not earn its place. See Part 7, and tell the trap.

**How do you know your search is good?** Commits as an exam, two halves, precision and recall. And what is missing: the real model.

**What happens in a project with 10,000 files?** `grep` reads them all. The slowest search on the four test projects took about one
second. `ripgrep` would be faster, but it would not change which files come back.

**Why not add one tool per feature?** Every tool costs tokens on every request, and the model has to choose it at the right moment. A
result that says the right thing needs neither.

## Recall check
1. Why was `search_code` not the answer?
2. Name the three ideas in BM25.
3. Which tools work without the index?
4. Why two import steps, and not one or ten?
5. Why did the first vector result look better than it was?

<details><summary>Answers</summary>

1. The model never chose it. Improving the tool it does choose helped at once.
2. Rare words say more, repetition fades, long files match by chance.
3. All except `search_code` and `code_outline` for folders.
4. One misses objects that another file passes on. Ten connect everything.
5. It also showed fewer files. Plain `grep` with the same cut gained more.
</details>
