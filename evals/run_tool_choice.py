"""Does the real model find the right code, and does it read little else?

    python evals/run_tool_choice.py               # the next prompts, up to 45 requests
    python evals/run_tool_choice.py --grep-only   # the same without search_code
    python evals/run_tool_choice.py --report      # only show the results so far

This uses the model and API key from your config.toml. Free models often allow only 50
requests a day, so a run stops before that (--requests N changes it), and the next run
goes on with the prompts that are left. Delete evals/results/ to start again.

The prompts are in evals/prompts.json, and for other projects in
evals/prompts.<name>.local.json, which git ignores. Read the answers yourself in
evals/results/*.md: whether the expected words appear is only a first check.

The agent can only read. Commands that would need your approval are refused, because
nobody is asked.
"""

import asyncio
from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agent.agent import Agent
from agent.events import AgentEventType
from config.config import ApprovalPolicy
from config.loader import load_config
from utils.paths import resolve_path

RESULTS = Path(__file__).with_name("results")
TOOLS = ["read_file", "grep", "glob", "list_dir", "shell", "search_code", "code_outline"]
MAX_TURNS = 15
DEFAULT_REQUESTS = 45
PAUSE_SEC = 5  # free models allow only a few requests a minute


@dataclass
class Prompt:
    project: str
    folder: Path
    type: str  # exact, idea, usage or change
    text: str
    files: list[str]  # what one has to read for a good answer
    words: list[str]  # what a correct answer mentions


@dataclass
class Result:
    project: str
    type: str
    prompt: str
    needed: list[str]
    calls: list[str] = field(default_factory=list)
    opened: list[str] = field(default_factory=list)
    answer: str = ""
    correct: bool = False
    requests: int = 0
    tokens: int = 0

    @property
    def precision(self) -> float | None:
        """The share of the opened files that was needed."""
        if not self.opened:
            return None
        return len(set(self.opened) & set(self.needed)) / len(self.opened)

    @property
    def recall(self) -> float:
        """The share of the needed files that was opened, or named in the answer."""
        seen = [f for f in self.needed if f in self.opened or Path(f).name in self.answer]
        return len(seen) / len(self.needed)


def load_prompts() -> list[Prompt]:
    folder = Path(__file__).parent
    prompts = []
    for file in [folder / "prompts.json", *sorted(folder.glob("prompts.*.local.json"))]:
        data = json.loads(file.read_text("utf-8"))
        project = Path(data.get("folder", ROOT)).resolve()
        prompts += [
            Prompt(project.name, project, item["type"], item["prompt"], item["files"], item["words"])
            for item in data["prompts"]
        ]
    return prompts


async def ask(prompt: Prompt, tools: list[str]) -> Result:
    config = load_config(ROOT)  # for the model and its key
    config.cwd = prompt.folder
    config.developer_instructions = None
    config.allowed_tools = tools
    config.approval = ApprovalPolicy.ON_REQUEST
    config.max_turns = MAX_TURNS
    config.mcp_servers = {}
    config.hooks_enabled = False

    result = Result(prompt.project, prompt.type, prompt.text, prompt.files)
    async with Agent(config) as agent:
        async for event in agent.run(prompt.text):
            if event.type == AgentEventType.TOOL_CALL_START:
                name, arguments = event.data.get("name"), event.data.get("arguments") or {}
                shown = ", ".join(f"{k}={str(v)[:60]}" for k, v in arguments.items())
                result.calls.append(f"{name}({shown})")
                if name == "read_file" and arguments.get("path"):
                    path = resolve_path(prompt.folder, str(arguments["path"]))
                    if path.is_file() and path.is_relative_to(prompt.folder):
                        opened = path.relative_to(prompt.folder).as_posix()
                        if opened not in result.opened:
                            result.opened.append(opened)
            elif event.type == AgentEventType.TEXT_COMPLETE:
                result.answer = event.data.get("content") or ""
            elif event.type == AgentEventType.AGENT_ERROR:
                raise RuntimeError(event.data.get("error"))
        result.requests = agent.session.turn_count
        result.tokens = agent.session.context_manager.total_usage.prompt_tokens

    answer = result.answer.replace("\\", "/").lower()
    result.correct = all(word.lower() in answer for word in prompt.words)
    return result


def load_results(label: str) -> list[Result]:
    file = RESULTS / f"{label}.jsonl"
    if not file.exists():
        return []
    lines = file.read_text("utf-8").splitlines()
    return [Result(**json.loads(line)) for line in lines if line]


def save_result(label: str, result: Result) -> None:
    RESULTS.mkdir(exist_ok=True)
    with open(RESULTS / f"{label}.jsonl", "a", encoding="utf-8") as file:
        file.write(json.dumps(asdict(result)) + "\n")
    with open(RESULTS / f"{label}.md", "a", encoding="utf-8") as file:
        calls = "\n".join(f"{n}. `{call}`" for n, call in enumerate(result.calls, 1))
        file.write(
            f"# {result.project}: {result.prompt}\n\n"
            f"Expected words found: {'yes' if result.correct else 'NO'}. "
            f"Needed files: {', '.join(result.needed)}\n\n"
            f"{calls or 'No tool was used.'}\n\n## Answer\n\n{result.answer}\n\n---\n\n"
        )


def show_report(label: str, results: list[Result], total: int) -> None:
    print(f"\n{label}: {len(results)} of {total} prompts")
    if not results:
        return
    for result in results:
        tools = " > ".join(call.partition("(")[0] for call in result.calls) or "no tool"
        precision = "  - " if result.precision is None else f"{result.precision:4.0%}"
        print(
            f"  {'ok ' if result.correct else 'BAD'} {result.project[:16]:16} "
            f"{result.type:7} precision {precision} recall {result.recall:4.0%} "
            f"{result.requests:>2} requests {result.tokens:>7,} tokens  {tools}"
        )

    known = [r.precision for r in results if r.precision is not None]
    number = len(results)
    print(
        f"  correct {sum(r.correct for r in results)}/{number}, "
        f"precision {sum(known) / max(1, len(known)):.0%}, "
        f"recall {sum(r.recall for r in results) / number:.0%}, "
        f"{sum(r.tokens for r in results) / number:,.0f} tokens each, "
        f"search_code used {sum('search_code(' in ' '.join(r.calls) for r in results)} times"
    )


async def main() -> None:
    arguments = sys.argv[1:]
    label = "grep-only" if "--grep-only" in arguments else "all-tools"
    tools = [t for t in TOOLS if label == "all-tools" or t != "search_code"]
    allowed = DEFAULT_REQUESTS
    if "--requests" in arguments:
        allowed = int(arguments[arguments.index("--requests") + 1])

    prompts = load_prompts()
    results = load_results(label)
    finished = {(result.project, result.prompt) for result in results}
    used = 0

    for prompt in prompts:
        if "--report" in arguments or (prompt.project, prompt.text) in finished:
            continue
        # A difficult prompt takes several requests. Do not start one that cannot end.
        if used + 6 > allowed:
            print(f"Stopped after {used} requests. Run again to go on.")
            break
        print(f"{prompt.project}: {prompt.text}", flush=True)
        try:
            result = await ask(prompt, tools)
        except RuntimeError as e:
            # For example the daily limit. It says nothing about the tools.
            print(f"Stopped, the model cannot be used: {e}")
            break
        used += result.requests
        results.append(result)
        save_result(label, result)
        await asyncio.sleep(PAUSE_SEC)

    show_report(label, results, len(prompts))


if __name__ == "__main__":
    asyncio.run(main())
