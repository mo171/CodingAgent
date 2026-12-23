import json
import logging
import os
import shutil
import sys
import tempfile
from typing import Any
from agent.outcome import Outcome
from config.config import Config, HookConfig, HookTrigger
from tools.base import ToolResult
from utils.text import truncate_middle
from workspace.command import CommandResult, run_command

# Operating systems limit the size of one environment variable.
MAX_ENV_VALUE_BYTES = 100_000
MAX_MESSAGE_CHARS = 4_000
# The exit code with which a before_tool hook stops the tool.
BLOCKS = 2

logger = logging.getLogger(__name__)


class HookSystem:
    def __init__(self, config: Config):
        self.config = config
        self.hooks: list[HookConfig] = []
        if self.config.hooks_enabled:
            self.hooks = [hook for hook in self.config.hooks if hook.enabled]
        self._reported: set[tuple[str, str]] = set()

    async def _run_all(
        self, trigger: HookTrigger, env: dict[str, str], tool: str | None = None
    ) -> list[tuple[HookConfig, CommandResult]]:
        """Run the hooks for this moment. Returns those that came to an end."""
        finished = []
        for hook in self.hooks:
            if hook.trigger != trigger or (hook.tools and tool not in hook.tools):
                continue
            try:
                result = await self._run_hook(hook, env)
            except Exception as e:
                self._report(hook, str(e))
                continue
            if result.timed_out:
                self._report(hook, f"no end after {hook.timeout_sec:g}s")
                continue
            finished.append((hook, result))
        return finished

    def _report(self, hook: HookConfig, problem: str) -> None:
        """A hook that does not work must not fail silently. Once is enough."""
        if (hook.name, problem) not in self._reported:
            self._reported.add((hook.name, problem))
            logger.warning(f"Hook '{hook.name}' does not work: {problem}")

    async def _run_hook(self, hook: HookConfig, env: dict[str, str]) -> CommandResult:
        cwd = self.config.cwd
        if hook.command:
            return await run_command(hook.command, cwd, env, hook.timeout_sec)
        if sys.platform == "win32":
            # Windows cannot start a .sh file, so hand the script to bash.
            if not shutil.which("bash"):
                raise RuntimeError(
                    "'script' needs bash. Install Git for Windows or use 'command'"
                )
            return await run_command("bash -s", cwd, env, hook.timeout_sec, hook.script)

        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".sh", delete=False, encoding="utf-8"
        ) as f:
            f.write("#!/bin/bash\n")
            f.write(hook.script)
            script_path = f.name
        try:
            os.chmod(script_path, 0o755)
            return await run_command(script_path, cwd, env, hook.timeout_sec)
        finally:
            os.unlink(script_path)

    @staticmethod
    def _get_message(result: CommandResult) -> str:
        text = "\n".join(filter(None, [result.stdout.strip(), result.stderr.strip()]))
        return truncate_middle(text, MAX_MESSAGE_CHARS)

    @staticmethod
    def _env_value(value: str | None) -> str:
        """Make any text safe to use as an environment variable."""
        data = (value or "").replace("\x00", "").encode("utf-8", errors="replace")
        if len(data) > MAX_ENV_VALUE_BYTES:
            data = data[:MAX_ENV_VALUE_BYTES] + b"... [truncated]"
        return data.decode("utf-8", errors="ignore")

    def _build_env(
        self,
        trigger: HookTrigger,
        tool_name: str | None = None,
        user_message: str | None = None,
        error: Exception | None = None,
    ) -> dict[str, str]:
        env = os.environ.copy()
        env["AI_AGENT_TRIGGER"] = trigger.value
        env["AI_AGENT_CWD"] = str(self.config.cwd)

        if tool_name:
            env["AI_AGENT_TOOL_NAME"] = tool_name

        if user_message:
            env["AI_AGENT_USER_MESSAGE"] = self._env_value(user_message)

        if error:
            env["AI_AGENT_ERROR"] = self._env_value(str(error))

        return env

    async def trigger_before_agent(self, user_message: str) -> None:
        env = self._build_env(
            HookTrigger.BEFORE_AGENT,
            user_message=user_message,
        )

        await self._run_all(HookTrigger.BEFORE_AGENT, env)

    async def trigger_after_agent(
        self,
        user_message: str,
        outcome: Outcome,
    ) -> None:
        env = self._build_env(
            HookTrigger.AFTER_AGENT,
            user_message=user_message,
        )
        env["AI_AGENT_RESPONSE"] = self._env_value(outcome.answer)
        env["AI_AGENT_STATUS"] = outcome.status.value
        verified = {True: "yes", False: "no", None: ""}[outcome.verified]
        env["AI_AGENT_VERIFIED"] = verified

        await self._run_all(HookTrigger.AFTER_AGENT, env)

    async def trigger_before_tool(
        self,
        tool_name: str,
        tool_params: dict[str, Any],
    ) -> str | None:
        """Returns why the tool may not run, if a hook ended with exit code 2."""
        env = self._build_env(HookTrigger.BEFORE_TOOL, tool_name=tool_name)
        env["AI_AGENT_TOOL_PARAMS"] = self._env_value(json.dumps(tool_params))

        for hook, result in await self._run_all(HookTrigger.BEFORE_TOOL, env, tool_name):
            if result.exit_code == BLOCKS:
                why = self._get_message(result) or "it gave no reason"
                return f"Blocked by the hook '{hook.name}': {why}"
            if result.exit_code:
                self._report(hook, f"exit code {result.exit_code}")
        return None

    async def trigger_after_tool(
        self,
        tool_name: str,
        tool_params: dict[str, Any],
        tool_result: ToolResult,
    ) -> list[str]:
        """Returns what the model should know, from hooks that found something."""
        env = self._build_env(HookTrigger.AFTER_TOOL, tool_name=tool_name)
        env["AI_AGENT_TOOL_PARAMS"] = self._env_value(json.dumps(tool_params))
        env["AI_AGENT_TOOL_RESULT"] = self._env_value(tool_result.to_model_output())

        notes = []
        for hook, result in await self._run_all(HookTrigger.AFTER_TOOL, env, tool_name):
            if result.exit_code:
                message = self._get_message(result) or "it gave no reason"
                notes.append(f"[Harness] The hook '{hook.name}' found a problem:\n{message}")
        return notes

    async def trigger_on_error(self, error: Exception) -> None:
        env = self._build_env(HookTrigger.ON_ERROR, error=error)

        await self._run_all(HookTrigger.ON_ERROR, env)
