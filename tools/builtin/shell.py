import os
from pathlib import Path
import re
from tools.base import Tool, ToolConfirmation, ToolInvocation, ToolKind, ToolResult
from pydantic import BaseModel, Field
import fnmatch

from utils.text import truncate_middle
from workspace.command import CommandResult, get_shell
from workspace.workspace import FileChanges

BLOCKED_COMMANDS = {
    "rm -rf /",
    "rm -rf ~",
    "rm -rf /*",
    "dd if=/dev/zero",
    "dd if=/dev/random",
    "mkfs",
    "fdisk",
    "parted",
    ":(){ :|:& };:",  # Fork bomb
    "chmod 777 /",
    "chmod -R 777",
    "shutdown",
    "reboot",
    "halt",
    "poweroff",
    "init 0",
    "init 6",
}


def find_blocked_command(command: str) -> str | None:
    """Return the blocked command contained in `command`, if there is one.

    Only whole words count: "halt" must not block "python halting_problem.py".
    """
    command = " ".join(command.lower().split())

    for blocked in BLOCKED_COMMANDS:
        pattern = r"(?<![\w.-])" + re.escape(blocked.lower())
        if blocked[-1].isalnum():
            pattern += r"(?![\w-])"
        if re.search(pattern, command):
            return blocked

    return None


class ShellParams(BaseModel):
    command: str = Field(..., description="The shell command to execute")
    timeout: int = Field(
        120, ge=1, le=600, description="Timeout in seconds (default: 120)"
    )
    cwd: str | None = Field(None, description="Working directory for the command")


class ShellTool(Tool):
    name = "shell"
    kind = ToolKind.SHELL
    description = (
        f"Execute a command with {get_shell().name}. Use this for tests, builds, scripts "
        f"and CLI tools. {get_shell().rules}"
    )

    schema = ShellParams

    MAX_OUTPUT_CHARS = 30_000

    async def get_confirmation(
        self, invocation: ToolInvocation
    ) -> ToolConfirmation | None:
        params = ShellParams(**invocation.params)

        if find_blocked_command(params.command):
            return ToolConfirmation(
                tool_name=self.name,
                params=invocation.params,
                description=f"Execute (BLOCKED): {params.command}",
                command=params.command,
                is_dangerous=True,
            )

        return ToolConfirmation(
            tool_name=self.name,
            params=invocation.params,
            description=f"Execute: {params.command}",
            command=params.command,
            is_dangerous=False,
        )

    async def execute(self, invocation: ToolInvocation) -> ToolResult:
        params = ShellParams(**invocation.params)

        if find_blocked_command(params.command):
            return ToolResult.error_result(
                f"Command blocked for safety: {params.command}",
                metadata={"blocked": True},
            )

        if params.cwd:
            cwd = Path(params.cwd)
            if not cwd.is_absolute():
                cwd = invocation.cwd / cwd
        else:
            cwd = invocation.cwd

        if not cwd.exists():
            return ToolResult.error_result(f"Working directory doesn't exist: {cwd}")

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
                "The output is what it printed until then"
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
        if ran.left_running:
            notes.append(
                "[Harness] Something this command started is still running, but nobody "
                "reads its output any more. If you need it, let it write to a file."
            )
        for what, files in (("changed", changes.changed), ("deleted", changes.deleted)):
            if files:
                more = f" and {len(files) - 10} more" if len(files) > 10 else ""
                names = ", ".join(files[:10])
                notes.append(f"[Harness] Files {what} by this command: {names}{more}")
        for file, problem in changes.errors.items():
            notes.append(f"[Harness] Syntax error in {file}, {problem}")
        return notes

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
