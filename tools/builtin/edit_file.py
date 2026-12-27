from typing import Any
from dataclasses import dataclass
from pathlib import Path
from safety.effects import Effects
from tools.base import (
    FileDiff,
    Tool,
    ToolConfirmation,
    ToolInvocation,
    ToolKind,
    ToolResult,
)
from pydantic import BaseModel, Field

from tools.search.usages import describe_usages
from utils.paths import resolve_path
from workspace.match import find_matches, show_difference, show_nearest
from workspace.workspace import Text, Unseen


class EditParams(BaseModel):
    path: str = Field(
        ...,
        description="Path to the file to edit (relative to working directory or absolute path)",
    )
    old_string: str = Field(
        "",
        description="The text to find and replace, copied from the file with its indentation. For new files, leave this empty.",
    )
    new_string: str = Field(
        ...,
        description="The text to replace old_string with. Can be empty to delete text",
    )
    replace_all: bool = Field(
        False, description="Replace all occurrences of old_string (default: false)"
    )


class CannotEdit(Exception):
    pass


@dataclass
class Edit:
    """An edit that is worked out but not yet made."""

    path: Path
    before: Text | None  # None for a new file
    content: str
    count: int = 0
    note: str = ""
    first_line: int = 1  # of the first change, in the new content
    changed_lines: int = 0

    @property
    def diff(self) -> FileDiff:
        return FileDiff(
            path=self.path,
            old_content=self.before.content if self.before else "",
            new_content=self.content,
            is_new_file=self.before is None,
        )


class EditTool(Tool):
    name = "edit"
    description = (
        "Edit a file by replacing text. Read the file first. The old_string must be "
        "unique in the file unless replace_all is true. Use this for precise, surgical "
        "edits. For creating new files or complete rewrites, use write_file instead."
    )
    kind = ToolKind.WRITE
    schema = EditParams

    SHOWN_LINES = 12

    def effects(self, params: dict[str, Any], cwd: Path) -> Effects:
        return Effects(writes=(resolve_path(cwd, params["path"]),))

    async def get_confirmation(self, invocation: ToolInvocation) -> ToolConfirmation:
        edit = self._prepare(invocation)
        what = "Edit file" if edit.before else "Create new file"
        return ToolConfirmation(
            tool_name=self.name,
            params=invocation.params,
            description=f"{what}: {edit.path}",
            diff=edit.diff,
        )

    async def execute(self, invocation: ToolInvocation) -> ToolResult:
        workspace = invocation.workspace
        try:
            edit = self._prepare(invocation)
            workspace.write(edit.path, edit.content, like=edit.before)
        except (CannotEdit, OSError, ValueError) as e:
            return ToolResult.error_result(str(e))

        old = edit.before.content if edit.before else None
        problem = workspace.finish_change(edit.path, old, edit.content)
        notes = [problem] if problem else []

        if edit.before is None:
            lines = len(edit.content.splitlines())
            return ToolResult.success_result(
                f"Created {edit.path} {lines} lines",
                diff=edit.diff,
                notes=notes,
                metadata={"path": str(edit.path), "is_new_file": True, "lines": lines},
            )

        difference = len(edit.content.splitlines()) - len(old.splitlines())
        output = f"Edited {edit.path}: replaced {edit.count} occurrence(s)"
        if difference:
            output += f" ({difference:+} lines)"
        if edit.note:
            output += f", found {edit.note}"
        output += f"\n{self._show(edit)}"
        output += await describe_usages(invocation.cwd, edit.path, old, edit.content)
        return ToolResult.success_result(
            output,
            diff=edit.diff,
            notes=notes,
            metadata={
                "path": str(edit.path),
                "replaced_count": edit.count,
                "line_diff": difference,
            },
        )

    def _prepare(self, invocation: ToolInvocation) -> Edit:
        """Work out the new content. Used for the question and for the edit itself, so
        that what is approved is what happens."""
        params = EditParams(**invocation.params)
        path = resolve_path(invocation.cwd, params.path)

        if not path.exists():
            if params.old_string:
                raise CannotEdit(
                    f"File does not exist: {path}. To create a new file, use an empty old_string."
                )
            return Edit(path, None, params.new_string)

        try:
            before = invocation.workspace.read(path)
            invocation.workspace.require_seen(path, before)
        except (Unseen, OSError, ValueError) as e:
            raise CannotEdit(str(e)) from e

        if not params.old_string:
            raise CannotEdit(
                "old_string is empty but file exists. Provide old_string to edit, or use write_file to overwrite."
            )

        # The content has only "\n" here, whatever the file and the model use.
        old = params.old_string.replace("\r\n", "\n")
        new = params.new_string.replace("\r\n", "\n")
        if old == new:
            raise CannotEdit(
                "No change made: old_string equals new_string. Put the changed text into "
                "new_string. If the file is already as it should be, go on without an edit."
            )

        matches = find_matches(before.content, old, new)
        if not matches:
            raise CannotEdit(self._describe_miss(path, before.content, old))
        if len(matches) > 1 and not (params.replace_all and not matches[0].note):
            raise CannotEdit(
                f"old_string found {len(matches)} times in {path}"
                f"{' ' + matches[0].note if matches[0].note else ''}. Either:\n"
                "1. Provide more context to make the match unique or\n"
                "2. Copy it exactly and set replace_all=true to replace all occurrences"
            )

        parts, end = [], 0
        for match in matches:
            parts += [before.content[end : match.start], match.new]
            end = match.end
        content = "".join(parts) + before.content[end:]
        if content == before.content:
            raise CannotEdit("No change made - the file already has this content")
        first = matches[0]
        return Edit(
            path,
            before,
            content,
            count=len(matches),
            note=first.note,
            first_line=before.content.count("\n", 0, first.start) + 1,
            changed_lines=first.new.count("\n") + 1,
        )

    def _show(self, edit: Edit) -> str:
        """The place as it is now, so that nobody has to read it again."""
        lines = edit.content.split("\n")
        start = max(1, edit.first_line - 2)
        end = min(len(lines), edit.first_line + edit.changed_lines + 1)
        shown = [f"{number:6}|{lines[number - 1]}" for number in range(start, end + 1)]
        if len(shown) > self.SHOWN_LINES:
            half = self.SHOWN_LINES // 2
            shown = [*shown[:half], "   ...", *shown[-half:]]
        return "\n".join(line[:300] for line in shown)

    def _describe_miss(self, path: Path, content: str, old: str) -> str:
        message = f"old_string not found in {path}. It was not changed."
        nearest = show_nearest(content, old)
        if nearest is None:
            return f"{message} Nothing in it looks similar. Is it the right file?"
        if difference := show_difference(content, old):
            message += f" These lines are not the same:\n{difference}\n"
        return (
            f"{message} The most similar place looks like this now. Copy from it, "
            f"without the line numbers:\n\n{nearest}"
        )
