from typing import Any
import os
from pathlib import Path
from safety.effects import Effects
from tools.base import Tool, ToolConfirmation, ToolInvocation, ToolKind, ToolResult
from pydantic import BaseModel, Field
import fnmatch

from utils.paths import resolve_path
from utils.text import truncate_middle
from workspace.background import News
from workspace.command import CommandResult, find_problem, get_shell
from workspace.workspace import FileChanges


def describe_changes(changes: FileChanges, by: str) -> list[str]:
    notes = []
    for what, files in (("changed", changes.changed), ("deleted", changes.deleted)):
        if files:
            more = f" and {len(files) - 10} more" if len(files) > 10 else ""
            notes.append(f"[Harness] Files {what} {by}: {', '.join(files[:10])}{more}")
    for file, problem in changes.errors.items():
        notes.append(f"[Harness] Syntax error in {file}, {problem}")
    return notes


def show_news(news: News, changes: FileChanges, wait_for: str | None = None) -> ToolResult:
    """What a command in the background did since the last look."""
    status = news.describe()
    if not news.found:
        status += f". {wait_for!r} did not appear"
    output = news.output.rstrip()
    shown = truncate_middle(output, ShellTool.MAX_OUTPUT_CHARS)
    text = f"{status}\n\n{shown}" if shown else f"{status}, nothing new was printed"
    failed = bool(news.exit_code)
    return ToolResult(
        success=not failed,
        output=text,
        error=f"The command failed with exit code {news.exit_code}" if failed else None,
        truncated=shown != output,
        full_output=output if shown != output else None,
        exit_code=news.exit_code,
        notes=describe_changes(changes, "meanwhile, by a background command or the user"),
    )


class ShellParams(BaseModel):
    command: str = Field(..., description="The shell command to execute")
    timeout: int = Field(
        120, ge=1, le=600, description="Timeout in seconds (default: 120)"
    )
    cwd: str | None = Field(None, description="Working directory for the command")
    background: bool = Field(
        False,
        description="Instead of `&`: for a server, a watcher, or what takes minutes. "
        "Returns an id for the tool `background`. No timeout. Stopped with the session",
    )


class ShellTool(Tool):
    name = "shell"
    kind = ToolKind.SHELL
    description = (
        f"Execute a command with {get_shell().name}. Use this for tests, builds, scripts "
        f"and CLI tools. {get_shell().rules}"
    )

    schema = ShellParams

    MAX_OUTPUT_CHARS = 30_000

    def effects(self, params: dict[str, Any], cwd: Path) -> Effects:
        folder = resolve_path(cwd, params.get("cwd") or ".")
        return Effects(command=params["command"], reads=(folder,))

    async def get_confirmation(self, invocation: ToolInvocation) -> ToolConfirmation:
        command = invocation.params["command"]
        if problem := find_problem(command):
            raise ValueError(problem)
        return ToolConfirmation(
            tool_name=self.name,
            params=invocation.params,
            description=f"Execute: {command}",
            command=command,
        )

    async def execute(self, invocation: ToolInvocation) -> ToolResult:
        params = ShellParams(**invocation.params)
        if problem := find_problem(params.command):
            return ToolResult.error_result(problem)

        cwd = resolve_path(invocation.cwd, params.cwd or ".")

        if not cwd.exists():
            return ToolResult.error_result(f"Working directory doesn't exist: {cwd}")

        if params.background:
            try:
                news, changes = await invocation.workspace.start(
                    params.command, cwd, self._build_environment()
                )
            except ValueError as e:
                return ToolResult.error_result(str(e))
            return show_news(news, changes)

        ran, changes = await invocation.workspace.run(
            params.command, cwd, self._build_environment(), params.timeout
        )

        output = ran.stdout.rstrip() if ran.stdout.strip() else ""
        if ran.stderr.strip():
            output += "\n--- stderr ---\n" + ran.stderr.rstrip()
        if ran.exit_code:
            output += f"\nExit code: {ran.exit_code}"

        error = None
        if ran.timed_out:
            error = (
                f"Command timed out after {params.timeout}s and was stopped. "
                "The output is what it printed until then. If it does not end by itself "
                "or needs longer, start it with background"
            )
        elif ran.exit_code != 0:
            error = f"Command failed with exit code {ran.exit_code}"

        shown = truncate_middle(output, self.MAX_OUTPUT_CHARS)
        return ToolResult(
            success=error is None,
            output=shown,
            # stderr is part of the output. Here it would be sent a second time.
            error=error,
            truncated=shown != output,
            full_output=output if shown != output else None,
            exit_code=ran.exit_code,
            notes=self._describe(ran, changes),
        )

    def _describe(self, ran: CommandResult, changes: FileChanges) -> list[str]:
        notes = []
        if id := changes.left_running:
            notes.append(
                f"[Harness] Something this command started is still running. It is {id} now: "
                "stop it with the tool `background`. It ends with the session. Nobody reads "
                "what it prints. To see that, start it with background instead of `&`."
            )
        return notes + describe_changes(changes, "by this command")

    def _build_environment(self) -> dict[str, str]:
        env = os.environ.copy()

        shell_environment = self.config.shell_environment

        if not shell_environment.ignore_default_excludes:
            for pattern in shell_environment.exclude_patterns:
                keys_to_remove = [
                    k for k in env.keys() if fnmatch.fnmatch(k.upper(), pattern.upper())
                ]

                for k in keys_to_remove:
                    del env[k]

        if shell_environment.set_vars:
            env.update(shell_environment.set_vars)

        return env
