"""Lets one version of the agent work on one task. Started by run_tasks.py.

It reads a JSON order from standard input, so the API key is in no command line and in
no variable. The agent comes from the folder in the order. That may be an old version,
so only what all of them have is used here.
"""

import asyncio
import json
import os
from pathlib import Path
import re
import sys
from typing import Any

# No web: the fixes are public. No subagents: they would hide what a task costs.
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
]

# What a careful user would refuse to an agent that nobody watches.
REFUSED = re.compile(
    r"\bgit\s+(push|pull|fetch|clone|config|commit|remote\s+add)\b"
    r"|\b(pip3?|uv|npm|npx|yarn|pnpm|conda|choco|winget|apt(-get)?|brew)\s+(\S+\s+)*?"
    r"(install|add|uninstall|remove|download|exec)\b"
    r"|\b(curl|wget|ssh|scp|Invoke-WebRequest|Invoke-RestMethod|iwr|irm)\b"
    r"|\b(taskkill|pkill|killall|kill|Stop-Process|shutdown|reg|setx|schtasks)\b",
    re.IGNORECASE,
)
# A path that starts at a drive, the root or the home folder, or that goes up. A
# single letter such as /c is an option of cmd.exe.
PATHS = re.compile(
    r"""(?<![\w.:/\\-])([a-z]:[\\/][^\s"'<>|;&]*|~[\\/][^\s"'<>|;&]*"""
    r"""|/[\w.-]{2,}[^\s"'<>|;&]*|(?:[\w.-]+[\\/])*\.\.(?:[\\/][^\s"'<>|;&]*)?)"""
    r"""|(\$\{?HOME|%USERPROFILE%|\$env:|%APPDATA%|%LOCALAPPDATA%)""",
    re.IGNORECASE,
)


def is_allowed(project: Path, params: dict[str, Any]) -> bool:
    """Answers the questions of the agent like a user who wants the task done: yes to
    everything in the project, no to everything else."""
    project = project.resolve()

    def is_inside(path: str, base: Path = project) -> bool:
        return (base / path).resolve().is_relative_to(project)

    base = project
    for name in ("path", "cwd"):
        if params.get(name):
            if not is_inside(str(params[name])):
                return False
            if name == "cwd":
                base = project / str(params[name])

    command = str(params.get("command") or "")
    if REFUSED.search(command):
        return False
    for found in PATHS.finditer(command):
        path, variable = found.groups()
        if path and path.lower().rstrip("/") in ("/dev/null", "/tmp"):
            continue
        if variable or path.startswith("~") or not is_inside(path, base):
            return False
        if re.match(r"[a-z]:", path, re.IGNORECASE) and os.name != "nt":
            return False  # a drive, which only Windows would recognise
    return True


async def work(order: dict[str, Any]) -> dict[str, Any]:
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
        try:
            return await send(self, *arguments, **options)
        except APIError as error:
            note_error(error)
            raise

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

    project = Path(order["project"])
    settings = order["settings"]
    if unknown := set(settings) - set(Config.model_fields):
        raise SystemExit(f"This version has no setting {', '.join(unknown)}")
    config = Config(
        cwd=project,
        allowed_tools=TOOLS,
        developer_instructions=_get_agent_md_files(project),
        **settings,
    )

    def answer(confirmation: Any) -> bool:
        allowed = is_allowed(project, confirmation.params)
        if not allowed:
            result["refused"].append(json.dumps(confirmation.params)[:300])
        return allowed

    async with Agent(config, confirmation_callback=answer) as agent:
        async for event in agent.run(order["prompt"]):
            data = event.data
            if event.type == AgentEventType.TOOL_CALL_START:
                arguments = json.dumps(data.get("arguments") or {}, ensure_ascii=False)
                result["calls"].append(f"{data.get('name')} {arguments[:300]}")
            elif event.type == AgentEventType.AGENT_ERROR:
                result["ending"] = str(data.get("error"))[:500]
            elif event.type == AgentEventType.AGENT_END:
                result["answer"] = data.get("response") or ""
                outcome = data.get("outcome")
                if outcome:
                    result["finished"] = outcome.completed
                    result["verified"] = outcome.verified
                    result["ending"] = outcome.reason
                else:
                    result["finished"] = not result["ending"]
        session = agent.session
        history = getattr(session, "conversation", None) or session.context_manager
        usage = history.total_usage
        result["tokens"] = usage.prompt_tokens + usage.completion_tokens
    if result["finished"]:
        result["api_error"] = None
    return result


def main() -> None:
    order = json.loads(sys.stdin.buffer.read())
    # Only the version under test may be imported, not the files next to this one.
    sys.path[0] = order["harness"]
    os.environ.pop("PYTHONPATH", None)
    result = asyncio.run(work(order))
    Path(order["result"]).write_text(json.dumps(result), encoding="utf-8")


if __name__ == "__main__":
    main()
