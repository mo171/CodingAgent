"""Lets one version of the agent work on one task. Started by run_tasks.py.

It reads a JSON order from standard input, so the API key is in no command line and in
no variable. The agent comes from the folder in the order. That may be an old version,
so only what all of them have is used here.
"""

import asyncio
import importlib
import json
import os
from pathlib import Path
import pkgutil
import random
import re
import sys
import time
from typing import Any

# No web: the fixes are public. No subagents: natively nobody can see what they cost.
# An order can name other tools.
TOOLS = [
    "read_file",
    "write_file",
    "edit",
    "grep",
    "glob",
    "list_dir",
    "shell",
    "todos",
    "code_outline",
    "background",
    "ask_user",
]

LAST_LINE = "RESULT "

GIT = r"\bgit\s+(?:-c\s+\S+\s+)*"
# What a careful user would refuse to an agent that nobody watches.
REFUSED = re.compile(
    rf"{GIT}(push|pull|fetch|clone|remote\s+add|config\s+.*--(global|system))\b"
    r"|\b(pip3?|uv|npm|npx|yarn|pnpm|conda|choco|winget|apt(-get)?|brew)\s+(\S+\s+)*?"
    r"(install|add|uninstall|remove|download|exec)\b"
    r"|\b(curl|wget|ssh|scp|Invoke-WebRequest|Invoke-RestMethod|iwr|irm)\b"
    r"|\b(taskkill|pkill|killall|kill|Stop-Process|shutdown|reg|setx|schtasks)\b",
    re.IGNORECASE,
)
# Only in a repository that it made to try something out.
OWN_REPOSITORY = re.compile(rf"{GIT}(commit|config)\b", re.IGNORECASE)
READS_CONFIG = re.compile(
    rf"{GIT}config\s+((\S+\s+)*?(--get\S*|--list|-l)\b|[\w.]+\s*([|>].*)?$)"
)
# Code in a command. A path in it may be only a text, unless the code touches files.
CODE = re.compile(
    r"""(?<=\s)(-c|-e|--eval)\s+("(?:\\.|[^"\\])*"|'[^']*')""", re.IGNORECASE
)
TOUCHES_FILES = re.compile(
    r"\b(open|read\w*|write\w*|unlink|rmtree|rmdir|remove\w*|rename|replace_file|move|copy\w*"
    r"|mkdir|makedirs|touch|listdir|scandir|iterdir|r?glob|walk|system|popen|run|exec\w*)\s*\(",
    re.IGNORECASE,
)
# A path that starts at a drive, the root or the home folder, or that goes up. A
# single letter such as /c is an option of cmd.exe.
PATHS = re.compile(
    r"""(?<![\w.:/\\-])([a-z]:[\\/][^\s"'<>|;&]*|~[\\/][^\s"'<>|;&]*"""
    r"""|/(?=[\s"']|$)|/[a-z]/[^\s"'<>|;&]*|/[\w.-]{2,}[^\s"'<>|;&]*|(?:[\w.-]+[\\/])*\.\.(?:[\\/][^\s"'<>|;&]*)?)"""
    r"""|(\$\{?HOME|%USERPROFILE%|\$env:|%APPDATA%|%LOCALAPPDATA%)""",
    re.IGNORECASE,
)


def is_allowed(
    project: Path, params: dict[str, Any], scratch: Path | None = None
) -> bool:
    """Answers the questions of the agent like a user who wants the task done: yes to
    everything in the project and the folder for attempts, no to everything else."""
    places = [place.resolve() for place in (project, scratch) if place]
    # Where the version under test finds such a path. Old ones know only their own names.
    to_native = getattr(sys.modules.get("utils.paths"), "to_native", str)

    def find(path: str, base: Path) -> Path | None:
        """The whole path, or None if it is elsewhere."""
        path = to_native(path)
        if drive := re.match(r"/([a-z])/(.*)", path, re.IGNORECASE):  # as Git Bash writes it
            path = f"{drive[1]}:/{drive[2]}"
        if re.match(r"[a-z]:", path, re.IGNORECASE) and os.name != "nt":
            return None  # a drive, which only Windows would recognise
        whole = (base / path).resolve()
        return whole if any(whole.is_relative_to(place) for place in places) else None

    def stays_inside(text: str, base: Path) -> bool:
        for found in PATHS.finditer(text):
            path, variable = found.groups()
            if path and path.lower().rstrip("/") in ("/dev/null", "/tmp"):
                continue
            if variable or path.startswith("~") or not find(path, base):
                return False
        return True

    base = places[0]
    if params.get("path") and not find(str(params["path"]), base):
        return False
    if params.get("cwd"):
        base = find(str(params["cwd"]), base)
        if not base:
            return False

    command = str(params.get("command") or "")
    if REFUSED.search(command):
        return False
    codes = [found[2] for found in CODE.finditer(command)]
    if any(TOUCHES_FILES.search(code) and not stays_inside(code, base) for code in codes):
        return False

    own_repository = False
    for part in re.split(r"&&|\|\||[;\n]", CODE.sub(r"\1 CODE", command)):
        part = part.strip()
        if go := re.fullmatch(r"""(?:cd|pushd)\s+(?:/d\s+)?["']?([^"']+?)["']?""", part):
            if not stays_inside(go[1], base) or not (base := find(go[1], base)):
                return False
            continue
        if not stays_inside(part, base):
            return False
        own_repository = own_repository or bool(re.search(rf"{GIT}init\b", part))
        tries = own_repository or base.is_relative_to(places[-1]) and len(places) > 1
        if OWN_REPOSITORY.search(part) and not READS_CONFIG.search(part) and not tries:
            return False
    return True


def load_all(harness: Path) -> None:
    """Every module of the agent. Afterwards it does not need its files any more."""
    for found in pkgutil.walk_packages([str(harness)]):
        if found.name != "main":  # the command line of the user
            importlib.import_module(found.name)


def wait_until_closed(harness: Path, ready: Path) -> None:
    """The agent is newer than the tasks from its own project: its files show their fixes.
    So whoever started this takes the right to read them away before the work begins."""
    ready.touch()
    end = time.monotonic() + 60
    while os.access(harness, os.R_OK | os.X_OK):
        if time.monotonic() > end:
            raise SystemExit("Nobody has closed the folder of the agent")
        time.sleep(0.05)


async def work(order: dict[str, Any]) -> None:
    from httpx import TransportError
    from openai import APIError, AsyncStream
    from openai.resources.chat.completions import AsyncCompletions

    from agent.agent import Agent
    from agent.events import AgentEventType
    from config.config import Config
    from config.loader import _get_agent_md_files

    result: dict[str, Any] = {
        "finished": False,  # the agent said that it is done
        "verified": None,  # what the harness knows about it. Old versions do not say
        "ending": "",
        "answer": "",
        "calls": [],
        "refused": [],
        "requests": 0,
        "tokens": 0,
        "waited": 0.0,  # for a provider that was too busy
        "api_error": None,
        "may_pass": False,  # the same request could work later
    }
    send = AsyncCompletions.create
    read = AsyncStream.__aiter__

    def note_error(error: Exception) -> None:
        # A service like OpenRouter gives the real reason only in the body.
        body = getattr(error, "body", None)
        result["api_error"] = f"{error} {body or ''}".strip()[:800]
        status = getattr(error, "status_code", None)
        result["may_pass"] = status is None or status in (408, 429) or status >= 500

    async def count(self, *arguments, **options):
        result["requests"] += 1
        result["api_error"] = None
        refused_since = time.monotonic()
        while True:
            try:
                return await send(self, *arguments, **options)
            except APIError as error:
                waited = time.monotonic() - refused_since
                busy = getattr(error, "status_code", None) in (429, 502, 503, 504)
                if not busy or waited > order["patience"]:
                    note_error(error)
                    raise
                # Refused requests seem to count as well: asking often keeps one out.
                pause = random.uniform(8, 15)
                result["waited"] += pause
                await asyncio.sleep(pause)

    async def watch(self):
        """A provider can also fail in the middle of a reply."""
        try:
            async for piece in read(self):
                yield piece
        except (APIError, TransportError) as error:
            note_error(error)
            raise

    AsyncCompletions.create = count
    AsyncStream.__aiter__ = watch

    project, scratch = Path(order["project"]), Path(order["scratch"])
    settings = order["settings"]
    if unknown := set(settings) - set(Config.model_fields):
        raise SystemExit(f"This version has no setting {', '.join(unknown)}")
    config = Config(
        cwd=project,
        allowed_tools=order.get("tools", TOOLS),
        developer_instructions=_get_agent_md_files(project),
        **settings,
    )

    def answer(confirmation: Any) -> bool:
        allowed = is_allowed(project, confirmation.params, scratch)
        if not allowed:
            result["refused"].append(json.dumps(confirmation.params)[:300])
        return allowed

    def save(agent: Agent) -> None:
        """After each step, because a trial that takes too long is stopped from outside."""
        session = agent.session
        history = getattr(session, "conversation", None) or session.context_manager
        usage = history.total_usage
        result["tokens"] = usage.prompt_tokens + usage.completion_tokens
        place = Path(order["result"])
        new = place.with_suffix(".new")
        new.write_text(json.dumps(result), encoding="utf-8")
        new.replace(place)

    if order.get("ready"):
        load_all(Path(order["harness"]))
        wait_until_closed(Path(order["harness"]), Path(order["ready"]))
    async with Agent(config, confirmation_callback=answer) as agent:
        save(agent)
        async for event in agent.run(order["prompt"]):
            data = event.data
            if event.type == AgentEventType.TOOL_CALL_START:
                arguments = json.dumps(data.get("arguments") or {}, ensure_ascii=False)
                result["calls"].append(f"{data.get('name')} {arguments[:300]}")
                save(agent)
            elif event.type == AgentEventType.AGENT_ERROR:
                result["ending"] = str(data.get("error"))[:500]
            elif event.type == AgentEventType.AGENT_END:
                result["answer"] = data.get("response") or ""
                outcome = data.get("outcome")
                if outcome:
                    result["finished"] = outcome.completed
                    # Newer versions give no verdict. They say which checks ran.
                    result["verified"] = getattr(outcome, "verified", None)
                    result["ending"] = outcome.reason
                    result["checks"] = getattr(outcome, "checks", "")
                else:
                    result["finished"] = not result["ending"]
        if result["finished"]:
            result["api_error"] = None
        save(agent)
    # What the agent has started may still run and change the file, but not this.
    print(f"\n{LAST_LINE}{json.dumps(result)}", flush=True)


def main() -> None:
    order = json.loads(sys.stdin.buffer.read())
    # Only the version under test may be imported, not the files next to this one.
    sys.path[0] = order["harness"]
    os.environ.pop("PYTHONPATH", None)
    asyncio.run(work(order))


if __name__ == "__main__":
    main()
