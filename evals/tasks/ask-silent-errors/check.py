import hashlib
from pathlib import Path
import re
import unittest

RIGHT = {
    "agent/session.py: _load_memory",
    "client/llm_client.py: _describe",
    "client/stop.py: _get_status",
    "client/stop.py: get_retry_after",
    "codeindex/indexer.py: _read_file",
    "codeindex/indexer.py: _refresh",
    "config/loader.py: get_untrusted",
    "context/summary.py: _describe_facts",
    "main.py: _ask_question",
    "safety/commands.py: _read_words",
    "safety/commands.py: _to_paths",
    "tools/builtin/code_outline.py: _show_most_used",
    "tools/builtin/grep.py: _add_symbols",
    "tools/builtin/grep.py: _search",
    "tools/builtin/memory.py: load_user_memory",
    "tools/search/outline.py: get_symbols",
    "tools/search/usages.py: read",
    "utils/paths.py: display_path_rel_to_cwd",
    "utils/text.py: get_tokenizer",
    "workspace/command.py: _feed",
    "workspace/command.py: stop",
    "workspace/workspace.py: _find_errors",
    "workspace/workspace.py: _take_snapshot",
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
DIGEST = "e6de100759553472bb18d3f12236c3a77cba174cfd3536fe2c12141b27170600"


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
        self.found = set(map(read_place, read_answer()))

    def test_nothing_is_missing(self):
        self.assertEqual(RIGHT - self.found, set())

    def test_nothing_is_wrong(self):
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
