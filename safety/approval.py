from dataclasses import dataclass
from enum import Enum
from pathlib import Path
import re
from typing import Any, Callable
from config.config import ApprovalPolicy
from tools.base import ToolConfirmation


class ApprovalDecision(str, Enum):
    APPROVED = "approved"
    REJECTED = "rejected"
    NEEDS_CONFIRMATION = "needs_confirmation"


@dataclass
class ApprovalContext:

    tool_name: str
    params: dict[str, Any]
    is_mutating: bool
    affected_paths: list[Path]
    command: str | None = None
    is_dangerous: bool = False


# Where a command name can begin: the start, after a separator, or after sudo.
# An optional folder covers forms such as /sbin/shutdown.
COMMAND_START = r"(?:^|[;&|(`]|\bsudo\s)\s*(?:\S*/)?"

DANGEROUS_PATTERNS = [
    # File system destruction
    r"(?<![\w-])rm\b(?=[^;&|]*\s(-[a-z]*r[a-z]*|--recursive)\b)[^;&|]*\s[\"']?([/~*]|\$HOME)",
    r"rmdir\s+[/~]",
    # Disk operations
    r"dd\s+if=",
    COMMAND_START + r"(mkfs(\.\w+)?|fdisk|parted)\b",
    # System control
    COMMAND_START + r"(shutdown|reboot|halt|poweroff)\b(?!\.)",
    COMMAND_START + r"init\s+[06]\b",
    # Permission changes on root
    r"chmod\s+(-R\s+)?777\s+[/~]",
    r"chown\s+-R\s+.*\s+[/~]",
    # Network exposure
    r"nc\s+-l",
    r"netcat\s+-l",
    # Code execution from network
    r"curl\s+.*\|\s*(bash|sh)",
    r"wget\s+.*\|\s*(bash|sh)",
    # Fork bomb
    r":\(\)\s*\{\s*:\|:&\s*\}\s*;",
]

# Patterns for safe commands (can be auto-approved). They describe how a single
# command starts. is_safe_command() makes sure nothing else is attached to it.
SAFE_PATTERNS = [
    # Information commands
    r"^(ls|dir|pwd|cd|echo|cat|head|tail|less|more|wc)(\s|$)",
    r"^(find|locate|which|whereis|file|stat)(\s|$)",
    # Development tools (read-only)
    r"^git\s+(status|log|diff|show)(\s|$)",
    r"^git\s+(branch|remote|tag)(\s+(-v|-vv|-a|-r|-l|--list|--all|--verbose))*\s*$",
    r"^(npm|yarn|pnpm)\s+(list|ls|outdated)(\s|$)",
    r"^pip\s+(list|show|freeze)(\s|$)",
    r"^cargo\s+(tree|search)(\s|$)",
    # Text processing (usually safe)
    r"^(grep|cut|tr|diff|comm)(\s|$)",
    r"^sort(?!.*\s[-/]o)(\s|$)",
    r"^uniq(\s+-\S+)*\s*$",
    r"^sed\s+-n\s+[\"']?\d+(,\d+)?p[\"']?(\s+[^-\s]\S*)*\s*$",
    # System info
    r"^(date|cal|uptime|whoami|id|groups|hostname|uname)(\s|$)",
    r"^(env|printenv|set)$",
    # Process info
    r"^(ps|top|htop|pgrep)(\s|$)",
]

# These join several commands. Every one of them is checked on its own.
COMMAND_SEPARATORS = re.compile(r"&&|\|\||[;|\n]")

# Anything else that can hide a command or write to a file.
SHELL_OPERATORS = re.compile(r"[&<>`\r]|\$\(")

# Throwing output away, or merging errors into it, changes nothing.
HARMLESS_REDIRECTS = re.compile(r"\d?>\s*(/dev/null|nul)\b|\d>&\d", re.IGNORECASE)

# Options that make a normally read-only command change or run something.
WRITE_OPTIONS = re.compile(
    r"\s(-delete|-exec|-execdir|-ok|-okdir|-fprint\w*|-fls|--output)\b",
    re.IGNORECASE,
)


def is_dangerous_command(command: str) -> bool:
    for pattern in DANGEROUS_PATTERNS:
        if re.search(pattern, command, re.IGNORECASE):
            return True

    return False


def is_safe_command(command: str) -> bool:
    command = HARMLESS_REDIRECTS.sub("", command)

    parts = [part.strip() for part in COMMAND_SEPARATORS.split(command)]

    if any(SHELL_OPERATORS.search(p) or WRITE_OPTIONS.search(p) for p in parts):
        return False

    return all(
        any(re.search(pattern, part, re.IGNORECASE) for pattern in SAFE_PATTERNS)
        for part in parts
    )


class ApprovalManager:
    def __init__(
        self,
        approval_policy: ApprovalPolicy,
        cwd: Path,
        confirmation_callback: Callable[[ToolConfirmation], bool] | None = None,
    ) -> None:
        self.approval_policy = approval_policy
        self.cwd = Path(cwd).resolve()
        self.confirmation_callback = confirmation_callback

    def _assess_command_safety(self, command: str) -> ApprovalDecision:
        if self.approval_policy == ApprovalPolicy.YOLO:
            return ApprovalDecision.APPROVED

        if is_dangerous_command(command):
            return ApprovalDecision.REJECTED

        if self.approval_policy == ApprovalPolicy.NEVER:
            if is_safe_command(command):
                return ApprovalDecision.APPROVED
            return ApprovalDecision.REJECTED

        if self.approval_policy in {ApprovalPolicy.AUTO, ApprovalPolicy.ON_FAILURE}:
            return ApprovalDecision.APPROVED

        if self.approval_policy == ApprovalPolicy.AUTO_EDIT:
            if is_safe_command(command):
                return ApprovalDecision.APPROVED

            return ApprovalDecision.NEEDS_CONFIRMATION

        if is_safe_command(command):
            return ApprovalDecision.APPROVED

        return ApprovalDecision.NEEDS_CONFIRMATION

    async def check_approval(self, context: ApprovalContext) -> ApprovalDecision:
        if not context.is_mutating:
            return ApprovalDecision.APPROVED

        if context.command:
            return self._assess_command_safety(context.command)

        for path in context.affected_paths:
            if not path.is_relative_to(self.cwd):
                return ApprovalDecision.NEEDS_CONFIRMATION

        if context.is_dangerous:
            if self.approval_policy == ApprovalPolicy.YOLO:
                return ApprovalDecision.APPROVED
            return ApprovalDecision.NEEDS_CONFIRMATION

        return ApprovalDecision.APPROVED

    def request_confirmation(self, confirmation: ToolConfirmation) -> bool:
        if self.confirmation_callback:
            result = self.confirmation_callback(confirmation)
            return result

        # Nobody can be asked, for example in a script. Only go ahead if the user
        # chose a policy that allows it.
        return self.approval_policy in {ApprovalPolicy.AUTO, ApprovalPolicy.YOLO}
