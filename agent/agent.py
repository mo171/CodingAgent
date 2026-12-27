from __future__ import annotations
from typing import AsyncGenerator, Callable
from agent.events import AgentEvent
from agent.run import Run
from agent.session import Session
from config.config import Config
from tools.base import Question, ToolConfirmation


class Agent:
    def __init__(
        self,
        config: Config,
        confirmation_callback: Callable[[ToolConfirmation], bool] | None = None,
        question_callback: Callable[[Question], str | None] | None = None,
    ):
        self.config = config
        self.session: Session | None = Session(self.config)
        manager = self.session.approval_manager
        manager.confirmation_callback = confirmation_callback
        manager.question_callback = question_callback

    async def run(self, message: str) -> AsyncGenerator[AgentEvent, None]:
        async for event in Run(self.config, self.session).go(message):
            yield event

    async def __aenter__(self) -> Agent:
        await self.session.initialize()
        return self

    async def __aexit__(
        self,
        exc_type,
        exc_val,
        exc_tb,
    ) -> None:
        if self.session:
            await self.session.tool_registry.workspace.close()
        if self.session and self.session.client and self.session.mcp_manager:
            await self.session.client.close()
            await self.session.mcp_manager.shutdown()
            self.session = None
