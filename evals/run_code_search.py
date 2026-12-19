"""How well do the search tools find code in this repository?

    python evals/run_code_search.py            # summary
    python evals/run_code_search.py --details  # also the rank for every question

A question counts as answered when one of its files is among the first five that a
strategy returns. MRR is the average of 1/rank, so first place counts most.

The questions were written before the search tools. Do not change them to improve a
score: add new ones instead.
"""

import asyncio
from collections import Counter
from dataclasses import dataclass
import json
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from codeindex.indexer import get_code_index
from config.config import Config
from tools.base import ToolInvocation
from tools.builtin.code_search import SearchCodeTool
from tools.builtin.grep import GrepTool
from utils.text import count_tokens

QUESTIONS = json.loads(Path(__file__).with_name("questions.json").read_text("utf-8"))
TOP = 5

# Words that say nothing about the code. A model would not search for them either.
FILLER = set(
    "a an and are by do does from how in is it its of on one ones or our that the "
    "their them then they this to up used uses using we what when where which who "
    "with code calls creates class".split()
)


@dataclass
class Answer:
    files: list[str]  # best first
    shown: str  # the text a model would receive


def code_files() -> list[str]:
    """Only code, and not this folder: the questions would find themselves."""
    listed = subprocess.run(
        ["git", "ls-files", "-co", "--exclude-standard", "*.py"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    return [path for path in listed if not path.startswith("evals/")]


async def grep_words(question: str) -> Answer:
    """Search for every useful word at once, then rank the files.

    Files with more of the different words win, then files with more matches. This
    is kinder to grep than real use, where the model gets the matches unranked.
    """
    words = [w for w in re.findall(r"\w+", question) if w.lower() not in FILLER]
    result = await GrepTool(Config(cwd=ROOT)).execute(
        ToolInvocation({"pattern": "|".join(words), "case_insensitive": True}, ROOT)
    )

    ranking = []
    for path in code_files():
        text = (ROOT / path).read_text("utf-8").lower()
        counts = Counter({word: text.count(word.lower()) for word in words})
        different = sum(count > 0 for count in counts.values())
        if different:
            ranking.append((-different, -counts.total(), path))

    return Answer([path for _, _, path in sorted(ranking)], result.output)


async def keywords(question: str) -> Answer:
    config = Config(cwd=ROOT)
    results = get_code_index(config).search(question, limit=30)
    files = dict.fromkeys(result.path for result in results)
    shown = await SearchCodeTool(config).execute(
        ToolInvocation({"query": question}, ROOT)
    )
    return Answer([f for f in files if not f.startswith("evals/")], shown.output)


STRATEGIES = {"grep": grep_words, "keywords": keywords}


async def measure(name: str, details: bool) -> dict[str, float]:
    ranks: dict[str, list[int | None]] = {}
    tokens = 0
    started = time.perf_counter()

    for item in QUESTIONS:
        answer = await STRATEGIES[name](item["question"])
        tokens += count_tokens(answer.shown)
        position = next(
            (n for n, path in enumerate(answer.files, 1) if path in item["files"]), None
        )
        ranks.setdefault(item["type"], []).append(position)
        if details:
            print(f"{name:10} {position or '-':>3}  {item['question']}")

    seconds = time.perf_counter() - started
    every = [rank for group in ranks.values() for rank in group]

    def hits(group: list[int | None]) -> str:
        return f"{sum(r is not None and r <= TOP for r in group)}/{len(group)}"

    return {
        "strategy": name,
        **{kind: hits(group) for kind, group in ranks.items()},
        "all": hits(every),
        "MRR": f"{sum(1 / r for r in every if r) / len(every):.2f}",
        "tokens": f"{tokens / len(QUESTIONS):,.0f}",
        "ms": f"{seconds * 1000 / len(QUESTIONS):.0f}",
    }


async def main() -> None:
    rows = [await measure(name, "--details" in sys.argv) for name in STRATEGIES]
    print("  ".join(f"{title:>10}" for title in rows[0]))
    for row in rows:
        print("  ".join(f"{value:>10}" for value in row.values()))


if __name__ == "__main__":
    asyncio.run(main())
