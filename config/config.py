from __future__ import annotations
from enum import Enum
import os
from pathlib import Path
from typing import Any, Literal
from dotenv import dotenv_values
from pydantic import BaseModel, Field, field_validator, model_validator

DEFAULT_PROJECT_NAME = "Get It Done"
DEFAULT_MODEL = "mistralai/devstral-2512:free"

# These belong in config.toml under [model]. Variables exported in the shell
# are a fallback, but .env cannot set them: one file to look in, not two.
MODEL_VARIABLES = {"API_KEY", "BASE_URL", "MODEL"}


def load_env_file(path: Path | None = None) -> None:
    """Load .env (project name and objective). Real variables always win."""
    for name, value in dotenv_values(path).items():
        if name not in MODEL_VARIABLES and value is not None:
            os.environ.setdefault(name, value)


load_env_file()


class ModelConfig(BaseModel):
    name: str = Field(default_factory=lambda: os.environ.get("MODEL") or DEFAULT_MODEL)
    base_url: str | None = None
    # Never part of a printed or dumped config.
    api_key: str | None = Field(None, repr=False, exclude=True)
    temperature: float = Field(default=1, ge=0.0, le=2.0)
    context_window: int = 256_000


class ShellEnvironmentPolicy(BaseModel):
    ignore_default_excludes: bool = False
    exclude_patterns: list[str] = Field(
        default_factory=lambda: ["*KEY*", "*TOKEN*", "*SECRET*"]
    )
    set_vars: dict[str, str] = Field(default_factory=dict)


class MCPServerConfig(BaseModel):
    enabled: bool = True
    startup_timeout_sec: float = 10
    # Its tools run without a question, whatever they do.
    trusted: bool = False

    # stdio transport
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    cwd: Path | None = None

    # http/sse transport
    url: str | None = None
    # Leave out to decide from the URL: "/sse" at the end means the older SSE.
    transport: Literal["http", "sse"] | None = None

    @property
    def uses_sse(self) -> bool:
        if self.transport:
            return self.transport == "sse"
        return (self.url or "").rstrip("/").endswith("/sse")

    @model_validator(mode="after")
    def validate_transport(self) -> MCPServerConfig:
        has_command = self.command is not None
        has_url = self.url is not None

        if not has_command and not has_url:
            raise ValueError(
                "MCP Server must have either 'command' (stdio) or 'url' (http/sse)"
            )

        if has_command and has_url:
            raise ValueError(
                "MCP Server cannot have both 'command' (stdio) and 'url' (http/sse)"
            )

        return self


class ApprovalPolicy(str, Enum):
    ON_REQUEST = "on-request"
    ON_FAILURE = "on-failure"
    AUTO = "auto"
    AUTO_EDIT = "auto-edit"
    NEVER = "never"
    YOLO = "yolo"


class HookTrigger(str, Enum):
    BEFORE_AGENT = "before_agent"
    AFTER_AGENT = "after_agent"
    BEFORE_TOOL = "before_tool"
    AFTER_TOOL = "after_tool"
    ON_ERROR = "on_error"


class HookConfig(BaseModel):
    name: str
    trigger: HookTrigger
    command: str | None = None  # python3 tests.py
    script: str | None = None  # *.sh
    timeout_sec: float = 30
    enabled: bool = True
    tools: list[str] | None = None  # only for these tools. None means for all

    @model_validator(mode="after")
    def validate_hook(self) -> HookConfig:
        if not self.command and not self.script:
            raise ValueError("Hook must either have 'command' or 'script'")
        return self


class CodeIndexConfig(BaseModel):
    # Turns off code_outline. The index holds the names and signatures in the code.
    enabled: bool = True


class Config(BaseModel):
    model: ModelConfig = Field(default_factory=ModelConfig)
    cwd: Path = Field(default_factory=Path.cwd, validate_default=True)
    shell_environment: ShellEnvironmentPolicy = Field(
        default_factory=ShellEnvironmentPolicy
    )
    hooks_enabled: bool = False
    hooks: list[HookConfig] = Field(default_factory=list)
    approval: ApprovalPolicy = ApprovalPolicy.ON_REQUEST
    # Look and plan, but change nothing. See PLAN_MODE in prompts/system.py
    plan_mode: bool = False
    max_turns: int = 100
    # Before work counts as done, somebody else tries it. See agent/check.py. Off, because it cost a
    # third of the tokens and did not solve more, see evals/records/README.md
    final_check: bool = False
    data_dir: Path | None = Field(
        None,
        description="Folder for memory, sessions and checkpoints. Defaults to the OS user data dir.",
    )
    code_index: CodeIndexConfig = Field(default_factory=CodeIndexConfig)
    mcp_servers: dict[str, MCPServerConfig] = Field(default_factory=dict)

    allowed_tools: list[str] | None = Field(
        None,
        description="If set, only these tools will be available to the agent",
    )

    developer_instructions: str | None = None
    user_instructions: str | None = None

    # Commands that test this project. Found from its files if left out.
    checks: list[str] | None = None

    # What the project brought along and the user has not allowed. See safety/trust.py
    untrusted: dict[str, Any] = Field(default_factory=dict, exclude=True)

    debug: bool = False
    # Write down every run in data_dir/traces, so that a failure can be explained.
    trace: bool = True

    @field_validator("cwd")
    @classmethod
    def make_cwd_absolute(cls, value: Path) -> Path:
        # Links and mapped drives stay as they are: cmd.exe cannot work in the
        # network path that resolve() would turn a mapped drive into.
        return Path(os.path.abspath(value.expanduser()))

    @property
    def api_key(self) -> str | None:
        return self.model.api_key or os.environ.get("API_KEY")

    @property
    def base_url(self) -> str | None:
        return self.model.base_url or os.environ.get("BASE_URL")

    @property
    def project_name(self) -> str:
        return os.environ.get("PROJECT_NAME") or DEFAULT_PROJECT_NAME

    @property
    def project_objective(self) -> str | None:
        return os.environ.get("PROJECT_OBJECTIVE")

    @property
    def model_name(self) -> str:
        return self.model.name

    @model_name.setter
    def model_name(self, value: str) -> None:
        self.model.name = value

    @property
    def temperature(self) -> float:
        return self.model.temperature

    @temperature.setter
    def temperature(self, value: float) -> None:
        self.model.temperature = value

    def validate(self) -> list[str]:
        errors: list[str] = []

        if not self.api_key:
            from config.loader import get_system_config_path

            errors.append(
                "No API key found. Add it under [model] as api_key = \"...\" in "
                f"{self.cwd / '.ai-agent' / 'config.toml'} (this project) or "
                f"{get_system_config_path()} (every project)"
            )

        if not self.cwd.exists():
            errors.append(f"Working directory does not exist: {self.cwd}")

        return errors

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")
