"""Does grep show the files that matter, and few others? Judged by real commits.

    python evals/run_commits.py ../some-project ../another-project
    python evals/run_commits.py              # the paths in evals/repos.local.txt
    python evals/run_commits.py --details    # also every commit

The message of a commit stands for the request of a user, and the files it changed for
the files that mattered. The project is put back to the state before the commit, in a
temporary clone. Then grep searches for the words of the message.

Every second commit is held back: change the ranking by looking at the "tuning" rows,
and judge it by the "held back" rows.

found      a needed file is shown with its matching lines
named      a needed file is shown, or at least listed by name
recall     the share of the needed files that is shown
precision  the share of the shown files that was needed
F0.5       recall and precision in one number, where precision counts more
function   the share of the changed functions whose name is anywhere in the output: the
           model can then read just that function

The numbers are low compared to clear questions: messages are vague, and a commit does
not change every file one had to read. They are for comparing two versions of grep.
"""

import asyncio
from dataclasses import dataclass
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from codeindex.languages import is_code_file
from codeindex.parser import parse_code
from config.config import Config
from tools.base import ToolInvocation
from tools.builtin.grep import GrepTool
from utils.text import count_tokens

REPOS_FILE = Path(__file__).with_name("repos.local.txt")
MAX_COMMITS = 200  # for each project
MAX_CHANGED_FILES = 8  # larger commits are about several things at once
MAX_WORDS = 8

# Words of commit messages that say nothing about the code.
NOISE = set(
    "a about according add added adding adds all also an and are as at be bug bugs but "
    "by can change changed changes chore code docs done each enhance enhanced error "
    "errors etc every feat file files final finalized fix fixed fixes for from get had "
    "has have how if implement implemented implements improve improved in into is issue "
    "issues it its later made major make meeting merge minor more new not now of on one "
    "or our per problem problems push refactor remove removed removing requested some "
    "sprint stable that the their then there these this to untested up update updated "
    "updates use used using via was we when where which will wip with work working "
    "you".split()
)


@dataclass
class Task:
    commit: str
    message: str
    words: list[str]
    changed: list[str]


@dataclass
class Score:
    found: float
    named: float
    recall: float
    precision: float
    f_half: float
    function: float | None  # None: the commit changed no function
    files: float
    tokens: float
    seconds: float


def git(folder: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", "-c", "core.longpaths=true", *arguments],
        cwd=folder,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    ).stdout


def get_words(message: str) -> list[str]:
    words = re.findall(r"[a-z_][a-z0-9_]{2,}", message.lower())
    return [word for word in dict.fromkeys(words) if word not in NOISE][:MAX_WORDS]


def get_tasks(folder: Path) -> list[Task]:
    log = git(
        folder, "log", "--no-merges", "--diff-filter=M", "--name-only",
        "--format=%x00%H%x01%s",
    )  # fmt: skip
    tasks: dict[str, Task] = {}
    for entry in log.split("\0")[1:]:
        commit, _, rest = entry.partition("\1")
        message, *files = [line for line in rest.splitlines() if line]
        changed = [file for file in files if is_code_file(file)]
        words = get_words(message)
        if 1 <= len(changed) <= MAX_CHANGED_FILES and len(words) >= 2:
            tasks.setdefault(message, Task(commit, message, words, changed))
    return list(tasks.values())[:MAX_COMMITS]


def get_changed_functions(folder: Path, task: Task) -> list[tuple[str, str]]:
    """The file and name of every function the commit changed, as it was before."""
    changed: list[tuple[str, str]] = []
    for path in task.changed:
        diff = git(
            folder, "diff", "--unified=0", f"{task.commit}~1", task.commit, "--", path
        )  # fmt: skip
        symbols = parse_code(path, (folder / path).read_bytes())
        for first, length in re.findall(r"^@@ -(\d+)(?:,(\d+))?", diff, re.MULTILINE):
            for line in range(int(first), int(first) + max(1, int(length or 1))):
                around = [s for s in symbols if s.start_line <= line <= s.end_line]
                if around:
                    inner = min(around, key=lambda s: s.end_line - s.start_line)
                    changed.append((path, inner.qualified_name))
    return list(dict.fromkeys(changed))


def is_named(output: str, path: str, name: str) -> bool:
    """Whether the function is named together with its file, not just anywhere."""
    for block in re.split(r"\n(?=\S)", output):
        if path in block and re.search(rf"(?<![\w.]){re.escape(name)}(?![\w.])", block):
            return True
    return False


async def run_task(folder: Path, task: Task) -> tuple[list[str], Score]:
    git(folder, "checkout", "--quiet", "--force", f"{task.commit}~1")
    started = time.perf_counter()
    result = await GrepTool(Config(cwd=folder)).execute(
        ToolInvocation({"pattern": "|".join(task.words)}, folder)
    )
    seconds = time.perf_counter() - started

    shown = re.findall(r"^(\S.*)\n  ", result.output, re.MULTILINE)
    needed = set(task.changed)
    hits = len(needed & set(shown))
    precision = hits / len(shown) if shown else 0.0
    functions = get_changed_functions(folder, task)
    named = [is_named(result.output, *function) for function in functions]
    recall = hits / len(needed)
    return shown, Score(
        found=float(hits > 0),
        named=float(any(file in result.output for file in needed)),
        recall=recall,
        precision=precision,
        # Counts precision twice as much as recall: wrong files cost tokens.
        f_half=1.25 * precision * recall / (0.25 * precision + recall) if hits else 0.0,
        function=sum(named) / len(named) if named else None,
        files=len(shown),
        tokens=count_tokens(result.output),
        seconds=seconds,
    )


def show(title: str, scores: list[Score]) -> None:
    if not scores:
        return

    def mean(name: str) -> float:
        values = [getattr(score, name) for score in scores]
        values = [value for value in values if value is not None]
        return sum(values) / max(1, len(values))

    print(
        f"{title:28}{len(scores):>5}{mean('found'):>8.0%}{mean('named'):>8.0%}{mean('recall'):>8.2f}"
        f"{mean('precision'):>11.2f}{mean('f_half'):>7.2f}{mean('function'):>10.2f}{mean('files'):>7.1f}"
        f"{mean('tokens'):>8,.0f}{max(s.tokens for s in scores):>8,.0f}"
        f"{max(s.seconds for s in scores):>8.1f}"
    )


async def main() -> None:
    paths = [argument for argument in sys.argv[1:] if not argument.startswith("--")]
    if not paths and REPOS_FILE.exists():
        paths = REPOS_FILE.read_text("utf-8").split("\n")
    paths = [path.strip() for path in paths if path.strip()]
    if not paths:
        sys.exit(f"Give one or more git projects, or list them in {REPOS_FILE}")

    print(
        f"{'':28}{'tasks':>5}{'found':>8}{'named':>8}{'recall':>8}{'precision':>11}{'F0.5':>7}{'function':>10}"
        f"{'files':>7}{'tokens':>8}{'most':>8}{'max s':>8}"
    )
    halves: dict[str, list[Score]] = {"tuning": [], "held back": []}

    for path in paths:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
            folder = Path(temporary).resolve() / "project"
            git(ROOT, "clone", "--quiet", "--no-checkout", str(Path(path).resolve()), str(folder))
            scores = []
            for number, task in enumerate(get_tasks(folder)):
                shown, score = await run_task(folder, task)
                scores.append(score)
                halves["held back" if number % 2 else "tuning"].append(score)
                if "--details" in sys.argv:
                    print(f"\n{task.message[:100]}\n  needed {task.changed}\n  shown  {shown}")
            show(Path(path).name, scores)

    for half, scores in halves.items():
        show(f"ALL, {half}", scores)


if __name__ == "__main__":
    asyncio.run(main())
