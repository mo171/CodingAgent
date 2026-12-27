from __future__ import annotations
import abc
from pathlib import Path
from pydantic import BaseModel, ValidationError
from enum import Enum
from typing import TYPE_CHECKING, Any, Callable
from dataclasses import dataclass, field
from pydantic.json_schema import model_json_schema

from config.config import Config
from safety.effects import UNKNOWN, Effects
from utils.text import truncate_middle

if TYPE_CHECKING:
    from workspace.workspace import Workspace

# The most text one tool result may add to the context. Tools set lower limits of
# their own. This one also covers MCP and custom tools, which may have none.
MAX_MODEL_OUTPUT_CHARS = 150_000


class ToolKind(str, Enum):
    READ = "read"
    WRITE = "write"
    SHELL = "shell"
    NETWORK = "network"
    MEMORY = "memory"
    MCP = "mcp"
    OTHER = "other"


@dataclass
class FileDiff:
    path: Path
    old_content: str
    new_content: str

    is_new_file: bool = False
    is_deletion: bool = False

    def to_diff(self) -> str:
        import difflib

        old_lines = self.old_content.splitlines(keepends=True)
        new_lines = self.new_content.splitlines(keepends=True)

        if old_lines and not old_lines[-1].endswith("\n"):
            old_lines[-1] += "\n"
        if new_lines and not new_lines[-1].endswith("\n"):
            new_lines[-1] += "\n"

        old_name = "/dev/null" if self.is_new_file else str(self.path)
        new_name = "/dev/null" if self.is_deletion else str(self.path)

        diff = difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile=old_name,
            tofile=new_name,
        )

        return "".join(diff)


@dataclass
class ToolResult:
    success: bool
    output: str
    error: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    truncated: bool = False
    diff: FileDiff | None = None
    exit_code: int | None = None
    from_user: bool = False  # the user said it, so it must not be forgotten

    # What the harness adds for the model, below the output.
    notes: list[str] = field(default_factory=list)
    # Everything, if `output` had to be shortened. The model can look it up in a file.
    full_output: str | None = None

    @classmethod
    def error_result(cls, error: str, output: str = "", **kwargs: Any):
        return cls(
            success=False,
            output=output,
            error=error,
            **kwargs,
        )

    @classmethod
    def success_result(cls, output: str, **kwargs: Any):
        return cls(
            success=True,
            output=output,
            error=None,
            **kwargs,
        )

    def to_model_output(self) -> str:
        if self.success:
            # Many commands print nothing. Say so: an empty message would look
            # like a missing answer.
            shown = self.output if self.output.strip() else "(no output)"
        else:
            shown = f"Error: {self.error}\n\nOutput:\n{self.output}"

        shown = truncate_middle(shown, MAX_MODEL_OUTPUT_CHARS)
        return "\n\n".join([shown, *self.notes])


@dataclass(frozen=True)
class Question:
    text: str
    options: tuple[str, ...] = ()
    details: str = ""  # Markdown to read first
    without_answer: str = "the agent decides"


@dataclass
class ToolInvocation:
    params: dict[str, Any]
    cwd: Path

    # Files and commands of the project. Always there when the registry calls.
    workspace: Workspace | None = None

    # How to ask the user, for tools that run an agent of their own.
    confirmation_callback: Callable[[ToolConfirmation], bool] | None = None
    # Returns None if there is no answer. Not there at all if nobody can answer.
    ask_user: Callable[[Question], str | None] | None = None


@dataclass
class ToolConfirmation:
    tool_name: str
    params: dict[str, Any]
    description: str

    diff: FileDiff | None = None
    command: str | None = None


class Tool(abc.ABC):
    name: str = "base_tool"
    description: str = "Base tool"
    kind: ToolKind = ToolKind.OTHER  # only for the screen, never for permission

    def __init__(self, config: Config) -> None:
        self.config = config


    @property
    def schema(self) -> dict[str, Any] | type["BaseModel"]:
        raise NotImplementedError("Tool must define schema property or class attribute")

    @abc.abstractmethod
    async def execute(self, invocation: ToolInvocation) -> ToolResult:
        pass

    def validate_params(self, params: dict[str, Any]) -> list[str]:
        schema = self.schema
        if isinstance(schema, type) and issubclass(schema, BaseModel):
            try:
                schema(**params)
            except ValidationError as e:
                errors = []
                for error in e.errors():
                    field = ".".join(str(x) for x in error.get("loc", []))
                    msg = error.get("msg", "Validation error")
                    errors.append(f"Parameter '{field}': {msg}")

                return errors
            except Exception as e:
                return [str(e)]

        return []

    def effects(self, params: dict[str, Any], cwd: Path) -> Effects:
        """What this call will do. A tool that does not say needs a question."""
        return UNKNOWN

    async def get_confirmation(self, invocation: ToolInvocation) -> ToolConfirmation:
        """What the user is shown before saying yes. Raises if the call cannot work:
        then nobody is asked and the model gets the reason."""
        return ToolConfirmation(
            tool_name=self.name,
            params=invocation.params,
            description=f"Execute {self.name}",
        )

    def to_openai_schema(self) -> dict[str, Any]:
        schema = self.schema

        if isinstance(schema, type) and issubclass(schema, BaseModel):

            json_schema = model_json_schema(schema, mode="serialization")
            parameters = {
                "type": "object",
                "properties": json_schema.get("properties", {}),
                "required": json_schema.get("required", []),
            }
            # Nested models are described here and referenced from "properties".
            if "$defs" in json_schema:
                parameters["$defs"] = json_schema["$defs"]

            return {
                "name": self.name,
                "description": self.description,
                "parameters": parameters,
            }

        if isinstance(schema, dict):
            result = {
                "name": self.name,
                "description": self.description,
            }

            if "parameters" in schema:
                result["parameters"] = schema["parameters"]
            else:
                result["parameters"] = schema

            return result

        raise ValueError(f"Invalid schema type for tool {self.name}: {type(schema)}")
