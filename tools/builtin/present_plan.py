import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent.persistence import PersistenceManager
from agent.plan import Plan, find_problems
from config.config import Config
from safety.effects import Effects
from tools.base import Question, Tool, ToolInvocation, ToolKind, ToolResult

START = "Start the work"
REVIEW = "Get a second opinion first"
YES = {"y", "yes", "ok", "okay", "go", "start", "approve", "approved"}
NO = {"n", "no", "not yet", "wait"}

APPROVED = (
    "The user approved the plan, and plan mode is over. Carry it out step by step, and do "
    "the check of each step before the next. The steps are your to-do list. If the code is "
    "not as the plan says, find the smallest way that still reaches the goal, and tell the "
    "user in the answer. Ask first if the user would get something else than planned."
)
WAIT = (
    "The user does not want to start yet. Stay in plan mode. End your reply with one short "
    "sentence and wait for the next message."
)
NOBODY = (
    "The plan is shown and saved. Nobody can approve it here, so the work does not start. "
    "End your reply with one short sentence. Do not repeat the plan."
)


class PresentPlanTool(Tool):
    """Only there in plan mode, see ToolRegistry.get_tools()."""

    name = "present_plan"
    description = (
        "Show the finished plan to the user, who starts the work, asks for changes or "
        "waits. This is the only way out of plan mode. It is checked against the project "
        "first: read every file you want to change. Always send the whole plan."
    )
    kind = ToolKind.OTHER
    schema = Plan

    def __init__(self, config: Config) -> None:
        super().__init__(config)
        self.forget()

    def forget(self) -> None:
        """For the next plan."""
        self.last: Plan | None = None
        self._told: set[str] = set()
        self._file: Path | None = None

    def effects(self, params: dict[str, Any], cwd: Path) -> Effects:
        return Effects(alone=True)

    async def execute(self, invocation: ToolInvocation) -> ToolResult:
        plan = Plan(**invocation.params)
        problems = await asyncio.to_thread(find_problems, plan, invocation.workspace)
        # Each problem goes back once. It may be the check that is wrong, so if it stays
        # the user decides.
        new = [text for about, text in problems.items() if about not in self._told]
        self._told.update(problems)
        if new:
            return ToolResult.error_result(
                "The user has not seen the plan yet, because it does not fit the project:\n- "
                + "\n- ".join(new)
                + "\nLook into the files, correct the plan and send all of it again."
            )

        self.last = plan
        shown = plan.show()
        if problems:
            shown += "\n\n## Not solved, found by the check\n\n- " + "\n- ".join(problems.values())
        self._file = PersistenceManager(self.config).save_plan(shown, self._file)
        shown += f"\n\n*Saved in {self._file.as_posix()}*"
        if invocation.ask_user is None:
            return ToolResult.success_result(NOBODY, metadata={"plan_shown": shown})
        return await self._ask(plan, shown, invocation)

    async def _ask(self, plan: Plan, shown: str, invocation: ToolInvocation) -> ToolResult:
        answer = invocation.ask_user(
            Question(
                "Start with this plan? Or write what should be different.",
                (START, REVIEW),
                details=shown,
                without_answer="not yet",
            )
        )
        if answer is None or answer.lower() in NO:
            return ToolResult.success_result(WAIT)
        if answer == START or answer.lower() in YES:
            return ToolResult.success_result(
                APPROVED, from_user=True, metadata={"approved_plan": plan}
            )
        if answer == REVIEW:
            return await self._review(shown, invocation)
        return ToolResult.success_result(
            f"The user wants the plan changed: {answer}\nLook into the files again where it "
            "matters, then send the whole plan again.",
            from_user=True,
        )

    async def _review(self, shown: str, invocation: ToolInvocation) -> ToolResult:
        from tools.subagents import PLAN_REVIEWER, SubagentTool

        requests = "\n\n".join(invocation.workspace.requests[-3:])
        goal = f"The user wrote:\n{requests}\n\nThe plan:\n\n{shown}"
        invocation.params = {"goal": goal}
        result = await SubagentTool(self.config, PLAN_REVIEWER).execute(invocation)
        if not result.success:
            return ToolResult.error_result(
                f"The second opinion failed: {result.error}. Send the same plan again."
            )
        return ToolResult.success_result(
            "The user wants a second opinion before deciding. Somebody who only knows the "
            f"request, the plan and the project says:\n\n{result.output}\n\nCheck each point "
            "in the code: it can be wrong. Improve the plan where it is right, and send the "
            "whole plan again."
        )
