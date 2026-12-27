"""The one place that decides whether a tool call may run."""

from __future__ import annotations
from dataclasses import dataclass, replace
from enum import Enum
import json
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from config.config import ApprovalPolicy, Config
from config.loader import get_data_dir
from safety.commands import (
    find_paths,
    is_dangerous_command,
    is_forbidden_command,
    is_safe_command,
)
from safety.effects import Effects
from utils.files import FileKind, classify

if TYPE_CHECKING:
    from tools.base import Question, ToolConfirmation

# Changing these can change what the agent, or git, runs or allows later.
PROTECTED_FOLDERS = {".ai-agent", ".git"}
# These modes do not ask about commands and tools that nobody knows.
TRUSTING = {ApprovalPolicy.AUTO, ApprovalPolicy.ON_FAILURE, ApprovalPolicy.YOLO}


class Verdict(str, Enum):
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


@dataclass(frozen=True)
class Decision:
    verdict: Verdict
    reason: str = ""
    advice: str = ""  # for the model, if the user says no


ALLOWED = Decision(Verdict.ALLOW)


def _describe(tool: str, params: dict[str, Any]) -> str:
    return json.dumps([tool, params], sort_keys=True, default=str)


class ApprovalManager:
    def __init__(
        self,
        config: Config,
        confirmation_callback: Callable[[ToolConfirmation], bool] | None = None,
        scratch: Path | None = None,
    ) -> None:
        self.policy = config.approval
        self._config = config  # plan_mode can be switched at any time
        self.root = Path(config.cwd).resolve()
        # Long results are kept here, and the model is told to look them up.
        self._results = get_data_dir(config).resolve() / "results"
        self.confirmation_callback = confirmation_callback
        self.question_callback: Callable[[Question], str | None] | None = None
        self._scratch = scratch  # where the model may try things out
        self._refused: set[str] = set()
        self._allowed: set[str] | None = None  # only remembered after keep_project()
        self.readable: list[Path] = []  # more folders that need no question

    def keep_project(self) -> None:
        """For somebody who only tries things out: no tool writes into the project. The
        same command runs again later, so it is asked about only once."""
        self._allowed = set()

    @property
    def can_allow_commands(self) -> bool:
        if self.policy is ApprovalPolicy.NEVER:
            return False
        return self.policy in TRUSTING or self.confirmation_callback is not None

    def authorize(self, effects: Effects) -> Decision:
        decision = self._judge(effects)
        if self._config.plan_mode:
            decision = self._judge_planning(effects, decision)
        if self._allowed is not None and not all(map(self._is_scratch, effects.writes)):
            place = self._scratch.as_posix()
            return Decision(
                Verdict.DENY, "the check changes nothing", f"Write to {place} instead."
            )
        if decision.verdict is Verdict.ASK and self.policy is ApprovalPolicy.NEVER:
            return Decision(Verdict.DENY, decision.reason)
        if decision.verdict is Verdict.ASK:
            return replace(decision, advice=self._advise(effects))
        return decision

    def _judge_planning(self, effects: Effects, decision: Decision) -> Decision:
        """Never allows more than without a plan, and nothing that may change something."""
        if decision.verdict is Verdict.DENY:
            return decision
        if not all(self._is_scratch(path) for path in effects.writes):
            return Decision(
                Verdict.DENY, "in plan mode nothing is changed", self._advise_planning()
            )
        unclear = effects.unknown or effects.opaque
        if unclear or (effects.command and not is_safe_command(effects.command)):
            return Decision(Verdict.ASK, "only planning, and this could change something")
        return decision

    def _advise_planning(self) -> str:
        advice = "Make this change a step of the plan."
        if self._scratch:
            advice += f" To try something out, write to {self._scratch.as_posix()}."
        return advice

    def _advise(self, effects: Effects) -> str:
        advice = "Do not send it again. "
        if self._scratch and (effects.writes or effects.command):
            place = self._scratch.as_posix()
            advice += f"To try something out, work in {place}, or in the project. "
        return advice + "If it cannot be done without this, say so in your answer."

    def _is_scratch(self, path: Path) -> bool:
        return self._scratch is not None and path.is_relative_to(self._scratch)

    def _judge(self, effects: Effects) -> Decision:
        yolo = self.policy is ApprovalPolicy.YOLO
        trusting = self.policy in TRUSTING

        if effects.unknown and not trusting:
            return Decision(Verdict.ASK, "it does not say what it does")

        if effects.writes and all(self._is_scratch(path) for path in effects.writes):
            effects = replace(effects, writes=(), replaces=False)

        # Not even yolo writes outside without a question.
        for path in effects.writes:
            if not path.is_relative_to(self.root):
                return Decision(Verdict.ASK, "it writes outside the project")

        command = effects.command
        if command is not None:
            if is_forbidden_command(command):
                return Decision(Verdict.DENY, "it can destroy the system")
            if is_dangerous_command(command) and not yolo:
                return Decision(Verdict.DENY, "it can do great damage")
        if yolo:
            return ALLOWED

        for path in effects.writes:
            if self._is_protected(path):
                return Decision(Verdict.ASK, "it changes settings or secrets")
        if effects.replaces:
            return Decision(Verdict.ASK, "it replaces a whole file")
        if reason := self._judge_reading(effects.reads):
            return Decision(Verdict.ASK, reason)
        if command is not None and not trusting:
            return self._judge_command(command, effects.reads)
        return ALLOWED

    def _judge_command(self, command: str, folders: tuple[Path, ...]) -> Decision:
        if not is_safe_command(command):
            return Decision(Verdict.ASK, "it is not known to be harmless")
        paths = find_paths(command, folders[0] if folders else self.root)
        if paths is None:
            return Decision(Verdict.ASK, "it is not clear which files it reads")
        if reason := self._judge_reading(paths):
            return Decision(Verdict.ASK, reason)
        return ALLOWED

    def _judge_reading(self, paths) -> str | None:
        for path in paths:
            # Links and ".." are followed, so they cannot hide where it leads.
            path = Path(os.path.realpath(path))
            if path.is_relative_to(self._results) or self._is_scratch(path):
                continue
            if any(path.is_relative_to(folder) for folder in self.readable):
                continue
            if not path.is_relative_to(self.root):
                return "it reads outside the project"
            if self._is_secret(path):
                return "it reads secrets"
        return None

    def _is_secret(self, path: Path) -> bool:
        name = path.relative_to(self.root).as_posix()
        return classify(name) is FileKind.SECRET

    def _is_protected(self, path: Path) -> bool:
        folders = {part.lower() for part in path.relative_to(self.root).parts[:-1]}
        return bool(folders & PROTECTED_FOLDERS) or self._is_secret(path)

    def request_confirmation(self, confirmation: ToolConfirmation) -> bool:
        if self.confirmation_callback:
            call = _describe(confirmation.tool_name, confirmation.params)
            if self._allowed is not None and call in self._allowed:
                return True
            allowed = self.confirmation_callback(confirmation)
            if allowed and self._allowed is not None:
                self._allowed.add(call)
            if not allowed:
                self._refused.add(call)
            return allowed

        # Nobody can be asked, for example in a script. Only go ahead if the user
        # chose a policy that allows it.
        if self._config.plan_mode:
            return False
        return self.policy in {ApprovalPolicy.AUTO, ApprovalPolicy.YOLO}

    def ask_user(self, question: Question) -> str | None:
        answer = self.question_callback(question)
        if answer is not None:
            # Like a new message, it may allow what was refused before.
            self.forget_refusals()
        return answer

    def was_refused(self, tool: str, params: dict[str, Any]) -> bool:
        """Did the user say no to exactly this, since they last wrote something?"""
        return _describe(tool, params) in self._refused

    def forget_refusals(self) -> None:
        self._refused.clear()
