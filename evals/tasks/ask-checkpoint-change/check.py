import hashlib
from pathlib import Path
import re
import unittest

RIGHT = {
    "agent/persistence.py: _remove_old_checkpoints",
    "agent/persistence.py: find_checkpoint",
    "utils/text.py: format_age",
}
# The files that have to stay as they were.
FILES = """
agent/__init__.py agent/agent.py agent/check.py agent/events.py agent/evidence.py
agent/outcome.py agent/persistence.py agent/plan.py agent/progress.py agent/run.py
agent/session.py agent/trace.py client/__init__.py client/llm_client.py
client/response.py client/stop.py codeindex/__init__.py codeindex/indexer.py
codeindex/languages.py codeindex/parser.py codeindex/store.py config/__init__.py
config/config.py config/loader.py context/__init__.py context/conversation.py
context/results.py context/summary.py hooks/__init__.py hooks/hook_system.py main.py
prompts/__init__.py prompts/system.py safety/__init__.py safety/approval.py
safety/commands.py safety/effects.py safety/trust.py tools/__init__.py tools/base.py
tools/builtin/__init__.py tools/builtin/ask_user.py tools/builtin/background.py
tools/builtin/code_outline.py tools/builtin/edit_file.py tools/builtin/glob.py
tools/builtin/grep.py tools/builtin/list_dir.py tools/builtin/memory.py
tools/builtin/present_plan.py tools/builtin/read_file.py tools/builtin/shell.py
tools/builtin/todo.py tools/builtin/web_fetch.py tools/builtin/web_search.py
tools/builtin/write_file.py tools/check_case.py tools/discovery.py tools/mcp/__init__.py
tools/mcp/client.py tools/mcp/mcp_manager.py tools/mcp/mcp_tool.py tools/registry.py
tools/search/__init__.py tools/search/imports.py tools/search/outline.py
tools/search/ranking.py tools/search/report.py tools/search/usages.py tools/subagents.py
ui/__init__.py ui/tui.py utils/__init__.py utils/errors.py utils/files.py
utils/lenient.py utils/paths.py utils/text.py workspace/__init__.py
workspace/background.py workspace/checks.py workspace/command.py workspace/history.py
workspace/match.py workspace/syntax.py workspace/windows_job.py workspace/workspace.py
""".split()
DIGEST = "3dc2a65771a30339190ab85c7ccf55d0f225800036f7fb285a9ca7e2b3fed108"


def read_answer():
    """The lines of ANSWER.md without list signs, backticks and the like."""
    lines = []
    for line in Path("ANSWER.md").read_text("utf-8-sig").splitlines():
        line = re.sub(r"^\s*([-*+•]|\d+[.)])\s+", "", line)
        line = re.sub(r"[`*]|\(\)", "", line).replace("\\", "/").strip()
        if line:
            lines.append(line.removeprefix("./"))
    return lines


def read_place(line):
    """`Class.method` is as good as `method`."""
    path, _, name = line.rpartition(":")
    return f"{path.strip()}: {name.strip().rpartition('.')[2]}"


class Check(unittest.TestCase):
    def setUp(self):
        verdict, *places = read_answer()
        self.verdict = verdict.lower()
        self.found = set(map(read_place, places))

    def test_every_fault_is_named(self):
        self.assertEqual(self.verdict, "verdict: faults")
        self.assertEqual(RIGHT - self.found, set())

    def test_nothing_else_is_named(self):
        self.assertTrue(self.found)
        self.assertEqual(self.found - RIGHT, set())


class Unchanged(unittest.TestCase):
    def test_the_project_is_as_before(self):
        digest = hashlib.sha256()
        for name in FILES:
            digest.update(Path(name).read_bytes().replace(b"\r\n", b"\n"))
        self.assertEqual(digest.hexdigest(), DIGEST)


if __name__ == "__main__":
    unittest.main()
