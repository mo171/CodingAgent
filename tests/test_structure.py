"""Who may do what in the code.

Most faults came back because the same job was done in several places and a fix reached
only one of them. So every job here has an owner. These tests read the source code and
fail when anything else does the job.

EXCEPTIONS lists what still breaks a rule today, and the step that ends it. The lists
may only get shorter: a new entry needs a good reason, and one that is no longer needed
has to go. If a test fails after your change, use the owner instead of adding a line.
"""

import ast
from collections import Counter
import os
from pathlib import Path
import unittest
from unittest import mock

from tests.helpers import open_fault

ROOT = Path(__file__).resolve().parent.parent
PACKAGES = (
    "agent client codeindex config context hooks prompts safety tools ui utils workspace".split()
)


class Function:
    """The code of one function, class or module, without what is nested inside."""

    def __init__(self, file: str, name: str):
        self.place = f"{file}:{name}"
        self.nodes: list[ast.AST] = []


def get_functions(source: str, file: str) -> list[Function]:
    functions = []

    def visit(node: ast.AST, current: Function, name: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                inner = f"{name}.{child.name}" if name else child.name
                function = Function(file, inner)
                functions.append(function)
                visit(child, function, inner)
            else:
                current.nodes.append(child)
                visit(child, current, name)

    module = Function(file, "")
    functions.append(module)
    visit(ast.parse(source), module, "")
    return functions


def read_project() -> list[Function]:
    files = [ROOT / "main.py"]
    for package in PACKAGES:
        files += sorted((ROOT / package).rglob("*.py"))
    return [
        function
        for file in files
        for function in get_functions(
            file.read_text("utf-8"), file.relative_to(ROOT).as_posix()
        )
    ]


def dotted(node: ast.AST) -> str:
    """`a.b.c` for an attribute, and `?.c` if it starts with something else."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{dotted(node.value)}.{node.attr}"
    return "?"


def writes_files(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    name = dotted(node.func)
    last = name.rpartition(".")[2]
    if last in {"write_text", "write_bytes", "unlink", "rmtree"}:
        return True
    if name in {"os.remove", "os.rename", "os.replace", "shutil.move", "shutil.copy"}:
        return True
    if last not in {"open", "ZipFile"}:
        return False
    # open(path, mode), ZipFile(path, mode) and path.open(mode)
    position = 1 if name == "open" or last == "ZipFile" else 0
    modes = node.args[position : position + 1]
    modes += [k.value for k in node.keywords if k.arg == "mode"]
    return any(
        not isinstance(mode, ast.Constant) or bool(set(str(mode.value)) & set("wax+"))
        for mode in modes
    )


def starts_processes(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    name = dotted(node.func)
    return name.startswith("subprocess.") or name in {
        "asyncio.create_subprocess_exec",
        "asyncio.create_subprocess_shell",
        "os.system",
        "os.popen",
    }


def touches_history(node: ast.AST) -> bool:
    return isinstance(node, ast.Attribute) and node.attr == "_log"


def asks_the_model(node: ast.AST) -> bool:
    return isinstance(node, ast.Call) and dotted(node.func).endswith(
        (".chat_completion", ".completions.create")
    )


def hides_errors(node: ast.AST) -> bool:
    """`except Exception` that neither uses the error, logs it nor raises."""
    if not isinstance(node, ast.ExceptHandler):
        return False
    if node.type is not None and dotted(node.type) not in {"Exception", "BaseException"}:
        return False
    for inner in ast.walk(ast.Module(node.body, [])):
        if isinstance(inner, ast.Raise):
            return False
        if isinstance(inner, ast.Name) and inner.id in {node.name, "logger"}:
            return False
    return True


# The owners: code whose job this is.
FILE_WRITERS = {
    "workspace/workspace.py:Workspace.write",
    "workspace/workspace.py:Workspace._put_back_file",
    # The archive of a checkpoint
    "workspace/workspace.py:Workspace.save_files",
    "workspace/workspace.py:Workspace._save_files",
    "workspace/workspace.py:Workspace.close",  # only its own scratch folder
    # The agent's own data, not the project.
    "agent/persistence.py:PersistenceManager.save_checkpoint",
    "agent/persistence.py:PersistenceManager.save_plan",
    "agent/persistence.py:PersistenceManager.save_session",
    "agent/trace.py:Trace._remove_old",
    "agent/trace.py:Trace.write",
    "safety/trust.py:trust",
    "context/results.py:ResultStore._remove_old",
    "context/results.py:ResultStore.save",
    "codeindex/store.py:Store.delete",
    "tools/builtin/memory.py:MemoryTool._save_memory",
}
PROCESS_STARTERS = {
    "workspace/command.py:_start",
    "workspace/command.py:find_tmp",
    "utils/files.py:_ask_git",
}
MODEL_CALLERS = {
    "agent/run.py:Run._ask",
    "client/llm_client.py:LLMClient._non_stream_response",
    "client/llm_client.py:LLMClient._stream_response",
    "agent/run.py:Run._summarise",
}
# Both fall back to something that works just as well.
ERROR_HIDERS = {
    "utils/paths.py:display_path_rel_to_cwd",
    "utils/text.py:get_tokenizer",
}

# Still to be ended, with the step of the plan that does it.
EXCEPTIONS: dict[str, dict[str, int]] = {
    "writes files": {},
    "starts processes": {},
    "hides errors": {},
    "tool without effects": {},
}


class StructureTests(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.functions = read_project()

    def places(self, rule) -> Counter[str]:
        return Counter(
            function.place
            for function in self.functions
            for node in function.nodes
            if rule(node)
        )

    def assert_only(self, found, owners: set[str], rule: str, advice: str) -> None:
        exceptions = EXCEPTIONS[rule]
        new = sorted(set(found) - owners - set(exceptions))
        self.assertFalse(new, f"{advice} New places: {new}")
        gone = sorted((owners | set(exceptions)) - set(found))
        self.assertFalse(gone, f"No longer needed, remove from this file: {gone}")

    def test_files_are_written_in_one_place(self):
        self.assert_only(
            self.places(writes_files),
            FILE_WRITERS,
            "writes files",
            "Tools change files only through the owner.",
        )

    def test_processes_are_started_in_one_place(self):
        self.assert_only(
            self.places(starts_processes),
            PROCESS_STARTERS,
            "starts processes",
            "Commands run only through the owner.",
        )

    def test_only_the_conversation_touches_the_history(self):
        files = {place.partition(":")[0] for place in self.places(touches_history)}
        self.assertEqual(files, {"context/conversation.py"})

    def test_the_model_is_asked_in_known_places(self):
        self.assertEqual(set(self.places(asks_the_model)), MODEL_CALLERS)

    def test_no_error_disappears(self):
        self.assert_only(
            self.places(hides_errors),
            ERROR_HIDERS,
            "hides errors",
            "Log the error, return it, or catch only the one you expect.",
        )

    def test_every_tool_says_what_it_does(self):
        silent = []
        for file in sorted((ROOT / "tools").rglob("*.py")):
            for node in ast.walk(ast.parse(file.read_text("utf-8"))):
                if not isinstance(node, ast.ClassDef):
                    continue
                if "Tool" not in [dotted(base) for base in node.bases]:
                    continue
                names = {getattr(item, "name", None) for item in node.body}
                if "effects" not in names:
                    silent.append(f"{file.relative_to(ROOT).as_posix()}:{node.name}")
        self.assert_only(
            silent,
            set(),
            "tool without effects",
            "Without effects() every call of the tool needs a question.",
        )


class RuleTests(unittest.TestCase):
    """The rules themselves: what they must catch, and what they must not."""

    def check(self, rule, bad: list[str], good: list[str]) -> None:
        for code, expected in [(c, True) for c in bad] + [(c, False) for c in good]:
            with self.subTest(code):
                nodes = [n for f in get_functions(code, "x.py") for n in f.nodes]
                self.assertEqual(any(map(rule, nodes)), expected)

    def test_writing(self):
        self.check(
            writes_files,
            [
                "Path(p).write_text(x)",
                "def f():\n    p.write_bytes(x)",
                "open(p, 'w')",
                "open(p, mode='ab')",
                "p.open('r+')",
                "open(p, mode)",
                "zipfile.ZipFile(p, 'w')",
                "os.replace(a, b)",
            ],
            ["zipfile.ZipFile(p)", "open(p)", "open(p, 'rb')", "p.open()", "p.read_text()", "text.replace(a, b)"],
        )

    def test_starting(self):
        self.check(
            starts_processes,
            ["subprocess.run(x)", "await asyncio.create_subprocess_shell(x)", "os.system(x)"],
            ["registry.run(x)", "asyncio.create_task(x)"],
        )

    def test_hiding(self):
        self.check(
            hides_errors,
            [
                "try:\n    f()\nexcept Exception:\n    pass",
                "try:\n    f()\nexcept:\n    x = 1",
                "try:\n    f()\nexcept Exception as e:\n    x = None",
            ],
            [
                "try:\n    f()\nexcept OSError:\n    pass",
                "try:\n    f()\nexcept Exception as e:\n    show(e)",
                "try:\n    f()\nexcept Exception:\n    logger.exception('x')",
                "try:\n    f()\nexcept Exception:\n    raise Other",
            ],
        )


class OpenFaultTests(unittest.IsolatedAsyncioTestCase):
    """The mark must not hide anything but the fault itself."""

    async def run_marked(self, test) -> None:
        await open_fault(9)(test)(self)

    async def test_the_fault_is_skipped(self):
        async def fails(_):
            self.fail("still wrong")

        with mock.patch.dict(os.environ):
            os.environ.pop("SHOW_OPEN_FAULTS", None)
            with self.assertRaisesRegex(unittest.SkipTest, "step 9: still wrong"):
                await self.run_marked(fails)

    async def test_a_fixed_fault_must_lose_its_mark(self):
        async def passes(_):
            pass

        with self.assertRaisesRegex(AssertionError, "Remove @open_fault"):
            await self.run_marked(passes)

    async def test_a_broken_test_is_not_a_fault(self):
        async def crashes(_):
            raise KeyError("typo")

        with self.assertRaises(KeyError):
            await self.run_marked(crashes)
