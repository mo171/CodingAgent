from tools.builtin.ask_user import AskUserTool
from tools.builtin.background import BackgroundTool
from tools.builtin.code_outline import CodeOutlineTool
from tools.builtin.edit_file import EditTool
from tools.builtin.glob import GlobTool
from tools.builtin.grep import GrepTool
from tools.builtin.list_dir import ListDirTool
from tools.builtin.memory import MemoryTool
from tools.builtin.present_plan import PresentPlanTool
from tools.builtin.read_file import ReadFileTool
from tools.builtin.shell import ShellTool
from tools.builtin.todo import TodosTool
from tools.builtin.web_fetch import WebFetchTool
from tools.builtin.web_search import WebSearchTool
from tools.builtin.write_file import WriteFileTool

__all__ = [
    "ReadFileTool",
    "WriteFileTool",
    "EditTool",
    "ShellTool",
    "BackgroundTool",
    "ListDirTool",
    "GrepTool",
    "GlobTool",
    "CodeOutlineTool",
    "WebSearchTool",
    "WebFetchTool",
    "TodosTool",
    "MemoryTool",
    "AskUserTool",
    "PresentPlanTool",
]


def get_all_builtin_tools() -> list[type]:
    return [
        ReadFileTool,
        WriteFileTool,
        EditTool,
        ShellTool,
        BackgroundTool,
        ListDirTool,
        GrepTool,
        GlobTool,
        CodeOutlineTool,
        WebSearchTool,
        WebFetchTool,
        TodosTool,
        MemoryTool,
        AskUserTool,
        PresentPlanTool,
    ]
