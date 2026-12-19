import asyncio
import os
from pathlib import Path
import re
import sys
from tools.base import Tool, ToolConfirmation, ToolInvocation, ToolKind, ToolResult
from pydantic import BaseModel, Field
import fnmatch

from utils.process import kill_process_tree
from utils.text import truncate_middle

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
    description = "Execute a shell command. Use this for running system commands, scripts and CLI tools."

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

        options = {
            "stdin": asyncio.subprocess.DEVNULL,
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
            "cwd": cwd,
            "env": self._build_environment(),
            "start_new_session": True,
        }
        if sys.platform == "win32":
            # cmd.exe must receive the command as it was written. Passing a list
            # of arguments would escape the double quotes in a way it cannot read.
            process = await asyncio.create_subprocess_shell(params.command, **options)
        else:
            process = await asyncio.create_subprocess_exec(
                "/bin/bash", "-c", params.command, **options
            )

        try:
            stdout_data, stderr_data = await asyncio.wait_for(
                process.communicate(),
                timeout=params.timeout,
            )
        except asyncio.CancelledError:
            # The user pressed Ctrl+C: do not leave the command running.
            await kill_process_tree(process)
            raise
        except asyncio.TimeoutError:
            await kill_process_tree(process)
            return ToolResult.error_result(f"Command timed out after {params.timeout}s")

        stdout = stdout_data.decode("utf-8", errors="replace")
        stderr = stderr_data.decode("utf-8", errors="replace")
        exit_code = process.returncode

        output = ""
        if stdout.strip():
            output += stdout.rstrip()

        if stderr.strip():
            output += "\n--- stderr ---\n"
            output += stderr.rstrip()

        if exit_code != 0:
            output += f"\nExit code: {exit_code}"

        return ToolResult(
            success=exit_code == 0,
            output=truncate_middle(output, self.MAX_OUTPUT_CHARS),
            # stderr is part of the output. Here it would be sent a second time.
            error=(
                f"Command failed with exit code {exit_code}" if exit_code != 0 else None
            ),
            truncated=len(output) > self.MAX_OUTPUT_CHARS,
            exit_code=exit_code,
        )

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
