"""Before the work counts as done, somebody else tries it.

A fresh agent gets the request and the changes, but not what the builder says about them. For
each thing that the request asks for it runs a command, and says before what must come out. The
harness compares. A case
that fails goes back to the builder, and afterwards the same commands run again, without a
model. As long as one fails, the run does not end as completed.
"""

from __future__ import annotations
import asyncio
import logging
from typing import TYPE_CHECKING, AsyncGenerator

from agent.events import AgentEvent, AgentEventType
from agent.evidence import Evidence
from client.response import TokenUsage
from config.config import Config
from context.summary import describe_answers
from tools.check_case import Case, CaseList, CaseShellTool, WithdrawCaseTool
from utils.text import truncate_middle
from workspace.workspace import Changed

if TYPE_CHECKING:
    from agent.agent import Agent
    from agent.session import Session

logger = logging.getLogger(__name__)

NOTES = 3  # how often the work goes back
REVIEWS = 2  # how often the checker looks at its own cases again
MAX_TURNS = 40
TIMEOUT_SEC = 900
MAX_DIFF_CHARS = 30_000
MAX_OUTPUT_CHARS = 1_500
SHOWN = 3
TOOLS = ["read_file", "grep", "glob", "list_dir", "code_outline", "write_file", "edit", "shell"]

FIRST = """Somebody else changed this project for the request below. Find out by trying whether the work does what was asked. You did not write it, and you do not repair it.

1. List for yourself each thing the request says: each case, each limit, each error, and what has to stay as it was.
2. Read the changed code and the code around it. Follow the data from where it really comes from to what the user gets: something on the way may drop or change it.
3. For each thing, run one command with `shell` and put the words of the request into `case`. Print what the work really gives, and write into `expect` what must be printed if it is right. Take that from the request, before you run it. The case holds if all of it is printed and the exit code is 0. Go through the function or command that the user would use, with data as it occurs in practice: several entries, older ones too, missing values.

- Only commands with `case` count. What you write does not.
- Longer scripts belong in the scratch folder. The project itself must stay as it is.
- Check only what the request says or what clearly follows from it. No matters of taste, and nothing it leaves open.
- That the project's own tests pass is one case at most. A test that fails for another reason than these changes is none.
- If a case fails, first make sure that your command is right.
- Stop when every thing was tried, after twelve cases at most. End with one sentence, and with a last line that is WORKS or DOES NOT WORK.

# The request

{request}

# What was changed

{changes}"""

UNMARKED = """None of your commands had `case`, so nothing you tried counts. Run it again: one command with `case` for each thing the request says. One script for all of them does not show which one fails."""

NOT_SHOWN = """You say that the work does not do what was asked, but no case shows it: all of them hold. Only cases count. Send one that fails because of what you found. If you cannot, end with WORKS."""

REVIEW = """The builder has worked on it and says:

{answer}

These of your cases still fail:

{cases}

Look at each of them again, and at the code as it is now. Does the request really ask for exactly this, and does your command test exactly this? If your command is wrong, send it corrected with the same `case`. If the request does not ask for it, use `withdraw_case`. Otherwise leave it. That the builder disagrees is no reason."""

NOTE = """[Harness] Before this counts as done, somebody who knows only the request and your changes tried it. This does not hold:

{cases}

Find the cause in the project and fix it there. The same commands run again when you are done, also those that hold now. If a case asks for something that the request does not say, change nothing for it and explain why: then it is looked at again."""


class FinalCheck:
    """The check of one run."""

    def __init__(self, config: Config, session: Session, evidence: Evidence):
        self._config = config
        self._session = session
        self._evidence = evidence
        self._found = CaseList()
        self._agent: Agent | None = None
        self._said = ""  # the last words of the checker
        self._problem = ""  # why there was no check
        self._left_changed: list[str] = []
        self._notes = self._reviews = self._changes_seen = 0
        self._may_ask = True

    # ── What follows from it ──────────────────────────────

    @property
    def failed(self) -> list[Case]:
        return [case for case in self._found.cases.values() if case.fails]

    def ask(self) -> str | None:
        """What goes back to the builder, or None."""
        if not self.failed or not self._may_ask or self._notes >= NOTES:
            return None
        self._notes += 1
        return NOTE.format(cases=_show(self.failed))

    def stop_asking(self) -> None:
        self._may_ask = False

    def explain(self) -> str:
        """Why the work is not done."""
        names = "; ".join(case.name for case in self.failed[:SHOWN])
        more = len(self.failed) - SHOWN
        return f"The final check does not hold: {names}" + (f" and {more} more" if more > 0 else "")

    @property
    def _objects(self) -> bool:
        return "DOES NOT WORK" in self._said.upper()

    @property
    def tried(self) -> bool:
        return any(case.tried for case in self._found.cases.values())

    def report(self) -> str:
        if self._problem:
            return f"No final check: {self._problem}."
        cases = self._found.cases.values()
        if not cases and not self._found.withdrawn:
            return ""
        parts = [f"Final check: {sum(c.holds for c in cases)} of {len(cases)} cases hold."]
        for title, names in (
            ("Does not hold", [case.name for case in self.failed]),
            ("Not tried again after the last change", [c.name for c in cases if not c.tried]),
            ("Withdrawn", [f"{n} ({why})" for n, why in self._found.withdrawn.items()]),
            ("The check changed these files and could not restore them", self._left_changed),
        ):
            if names:
                parts.append(f"{title}: {'; '.join(names)}.")
        if self._objects and not self.failed and not self._reviews:
            said = truncate_middle(" ".join(self._said.split()), 400)
            parts.append(f"The checker still objects, without a case that shows it: {said}")
        return " ".join(parts)

    # ── Trying it ─────────────────────────────────────────

    def is_due(self) -> bool:
        return (
            self._config.final_check
            and not self._config.plan_mode
            and not self._problem
            and self._evidence.changed_code
        )

    async def run(self, answer: str) -> AsyncGenerator[AgentEvent, None]:
        """After each "done" of the builder."""
        if self._agent is None:
            if obstacle := self._find_obstacle():
                self._problem = obstacle
                return
            yield AgentEvent.notice("Trying the work against your request (/check off ends this)")
            await self._open()
            ended = await self._ask_checker(self._write_first())
            if not self._found.cases and not ended:
                ended = await self._ask_checker(UNMARKED)
            if self._found.cases and self._objects and not self.failed:
                await self._ask_checker(NOT_SHOWN)
            if not self._found.cases:
                self._problem = f"no case was tried{ended}"
        else:
            if self._count_changes() != self._changes_seen:
                yield AgentEvent.notice(f"Trying {len(self._found.cases)} cases again")
                await self._try_again()
            if self.failed and self._reviews < REVIEWS:
                self._reviews += 1
                yield AgentEvent.notice("Looking again at the cases that do not hold")
                review = REVIEW.format(answer=answer or "(nothing)", cases=_show(self.failed))
                await self._ask_checker(review)
        self._changes_seen = self._count_changes()
        self._session.trace.write(
            "check",
            cases={case.name: case.holds for case in self._found.cases.values()},
            withdrawn=self._found.withdrawn,
            problem=self._problem,
        )

    def _find_obstacle(self) -> str:
        allowed = self._config.allowed_tools
        if allowed and "shell" not in allowed:
            return "the tool shell is not allowed"
        if not self._session.approval_manager.can_allow_commands:
            return "nobody can allow its commands"
        return ""

    def _count_changes(self) -> int:
        facts = self._session.tool_registry.workspace.facts
        return sum(isinstance(fact, Changed) for fact in facts)

    def _write_first(self) -> str:
        workspace = self._session.tool_registry.workspace
        request = "\n\n".join(workspace.requests[-3:])
        if answers := describe_answers(self._session.conversation.log):
            request += f"\n\n{answers}"
        if plan := self._session.plan:
            request += f"\n\nThe user approved this plan:\n\n{plan.show()}"
        return FIRST.format(
            request=request, changes=workspace.show_request_changes(MAX_DIFF_CHARS)
        )

    async def _open(self) -> None:
        from agent.agent import Agent

        config = self._config.model_copy(deep=True)
        config.final_check = False
        config.max_turns = MAX_TURNS
        config.mcp_servers = {}
        allowed = self._config.allowed_tools
        config.allowed_tools = [name for name in TOOLS if not allowed or name in allowed]
        config.allowed_tools.append(WithdrawCaseTool.name)

        manager = self._session.approval_manager
        agent = Agent(config, manager.confirmation_callback)
        registry = agent.session.tool_registry
        registry.unregister("shell")
        registry.register(CaseShellTool(config, self._found))
        registry.register(WithdrawCaseTool(config, self._found))
        agent.session.approval_manager.keep_project()
        self._agent = agent
        await agent.__aenter__()
        # The builder may look at the scripts that its work did not pass.
        manager.readable.append(registry.workspace.scratch)

    async def _ask_checker(self, prompt: str) -> str:
        """Returns how it ended, if not well."""
        ended = ""

        async def work() -> None:
            nonlocal ended
            async for event in self._agent.run(prompt):
                if event.type == AgentEventType.AGENT_END:
                    ended = event.data["outcome"].reason
                    self._said = event.data["outcome"].answer or ""

        try:
            await asyncio.wait_for(work(), TIMEOUT_SEC)
        except asyncio.TimeoutError:
            ended = f"stopped after {TIMEOUT_SEC} seconds"
        except Exception as e:
            logger.warning("The final check failed", exc_info=True)
            ended = f"{type(e).__name__}: {e}"
        finally:
            conversation = self._agent.session.conversation
            self._session.conversation.total_usage += conversation.total_usage
            conversation.total_usage = TokenUsage()
            await self._take_back()
        return f" ({ended})" if ended else ""

    async def _try_again(self) -> None:
        """The same commands, the same rules, no model."""
        self._said = ""  # that was about the code before
        session = self._agent.session
        session.tool_registry.workspace.begin_request("Final check")
        for case in list(self._found.cases.values()):
            case.tried = False  # until the tool has put a new result in its place
            await session.tool_registry.invoke(
                "shell",
                case.params,
                self._config.cwd,
                session.hook_system,
                session.approval_manager,
            )
        await self._take_back()

    async def _take_back(self) -> None:
        """Trying something out can leave files behind. The work must not look different
        because somebody checked it."""
        own = self._session.tool_registry.workspace
        # What still runs for the builder may have changed them as well.
        restore = not own.background.running
        left = await self._agent.session.tool_registry.workspace.take_back(restore)
        self._left_changed += [name for name in left if name not in self._left_changed]

    async def close(self) -> None:
        if self._agent is None:
            return
        agent, self._agent = self._agent, None
        scratch = agent.session.tool_registry.workspace.scratch
        readable = self._session.approval_manager.readable
        if scratch in readable:
            readable.remove(scratch)
        await agent.__aexit__(None, None, None)


def _show(cases: list[Case]) -> str:
    parts = []
    for case in cases:
        output = truncate_middle(case.output.strip(), MAX_OUTPUT_CHARS) or "(no output)"
        parts.append(f"## {case.name}\n\n{case.params['command']}\n\n{case.ending}. It printed:\n{output}")
    return "\n\n".join(parts)
