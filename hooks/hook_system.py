import asyncio
import json
import os
import shutil
import sys
import tempfile
from typing import Any
from config.config import Config, HookConfig, HookTrigger
from tools.base import ToolResult
from utils.process import kill_process_tree

# Operating systems limit the size of one environment variable.
MAX_ENV_VALUE_BYTES = 100_000


class HookSystem:
    def __init__(self, config: Config):
        self.config = config
        self.hooks: list[HookConfig] = []
        if self.config.hooks_enabled:
            self.hooks = [hook for hook in self.config.hooks if hook.enabled]

    async def _run_hook(self, hook: HookConfig, env: dict[str, str]) -> None:
        try:
            if hook.command:
                await self._run_command(hook.command, hook.timeout_sec, env)
            elif sys.platform == "win32":
                # Windows cannot start a .sh file, so hand the script to bash.
                if not shutil.which("bash"):
                    raise RuntimeError(
                        f"Hook '{hook.name}' uses 'script', which needs bash. "
                        "Install Git for Windows or use 'command'."
                    )
                await self._run_command("bash -s", hook.timeout_sec, env, hook.script)
            else:
                with tempfile.NamedTemporaryFile(
                    mode="w", suffix=".sh", delete=False, encoding="utf-8"
                ) as f:
                    f.write("#!/bin/bash\n")
                    f.write(hook.script)
                    script_path = f.name
                try:
                    os.chmod(script_path, 0o755)
                    await self._run_command(script_path, hook.timeout_sec, env)
                finally:
                    os.unlink(script_path)
        except Exception as e:
            print(e)

    async def _run_command(
        self,
        command: str,
        timeout: float,
        env: dict[str, str],
        stdin_text: str | None = None,
    ) -> None:
        process = await asyncio.create_subprocess_shell(
            command,
            stdin=(
                asyncio.subprocess.DEVNULL
                if stdin_text is None
                else asyncio.subprocess.PIPE
            ),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=self.config.cwd,
            env=env,
            start_new_session=True,
        )

        try:
            stdin_data = None if stdin_text is None else stdin_text.encode("utf-8")
            await asyncio.wait_for(process.communicate(stdin_data), timeout=timeout)
        except asyncio.CancelledError:
            await kill_process_tree(process)
            raise
        except asyncio.TimeoutError:
            await kill_process_tree(process)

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

        for hook in self.hooks:
            if hook.trigger == HookTrigger.BEFORE_AGENT:
                await self._run_hook(hook, env)

    async def trigger_after_agent(
        self,
        user_message: str,
        agent_response: str | None,
        status: str,
    ) -> None:
        env = self._build_env(
            HookTrigger.AFTER_AGENT,
            user_message=user_message,
        )
        env["AI_AGENT_RESPONSE"] = self._env_value(agent_response)
        env["AI_AGENT_STATUS"] = status

        for hook in self.hooks:
            if hook.trigger == HookTrigger.AFTER_AGENT:
                await self._run_hook(hook, env)

    async def trigger_before_tool(
        self,
        tool_name: str,
        tool_params: dict[str, Any],
    ) -> None:
        env = self._build_env(HookTrigger.BEFORE_TOOL, tool_name=tool_name)
        env["AI_AGENT_TOOL_PARAMS"] = self._env_value(json.dumps(tool_params))

        for hook in self.hooks:
            if hook.trigger == HookTrigger.BEFORE_TOOL:
                await self._run_hook(hook, env)

    async def trigger_after_tool(
        self,
        tool_name: str,
        tool_params: dict[str, Any],
        tool_result: ToolResult,
    ) -> None:
        env = self._build_env(HookTrigger.AFTER_TOOL, tool_name=tool_name)
        env["AI_AGENT_TOOL_PARAMS"] = self._env_value(json.dumps(tool_params))
        env["AI_AGENT_TOOL_RESULT"] = self._env_value(tool_result.to_model_output())

        for hook in self.hooks:
            if hook.trigger == HookTrigger.AFTER_TOOL:
                await self._run_hook(hook, env)

    async def trigger_on_error(self, error: Exception) -> None:
        env = self._build_env(HookTrigger.ON_ERROR, error=error)

        for hook in self.hooks:
            if hook.trigger == HookTrigger.ON_ERROR:
                await self._run_hook(hook, env)
