"""After a signature changes, the model is told who uses it."""

import subprocess
from unittest import mock

from tests.test_files import FileTestCase

DETECTOR = "class LoopDetector:\n    def check(self, limit):\n        return limit\n"


class UsageTests(FileTestCase):
    async def edit(self, path, old, new, **params):
        result = await self.invoke(
            "edit", {"path": path, "old_string": old, "new_string": new, **params}
        )
        self.assertTrue(result.success, result.error)
        return result.output

    async def test_a_changed_signature_shows_who_calls_it(self):
        self.write("detector.py", DETECTOR)
        self.write(
            "agent.py",
            "from detector import LoopDetector\n\n"
            "def run():\n    return LoopDetector().check(3)\n",
        )
        output = await self.edit("detector.py", "(self, limit)", "(self, limit, strict)")
        self.assertIn("LoopDetector.check: signature changed", output)
        self.assertIn("agent.py\n     4| return LoopDetector().check(3)", output)

    async def test_a_removed_name_is_reported(self):
        self.write("a.py", "def old_name():\n    pass\n")
        self.write("b.py", "from a import old_name\nold_name()\n")
        output = await self.edit("a.py", "old_name", "new_name")
        self.assertIn("old_name: removed", output)
        self.assertIn("     2| old_name()", output)

    async def test_changes_inside_a_function_are_not_reported(self):
        self.write("a.py", "def f(x):\n    return x\n")
        self.write("b.py", "from a import f\nf(1)\n")
        output = await self.edit("a.py", "return x", "return x + 1")
        self.assertNotIn("b.py", output)

    async def test_new_formatting_is_no_new_signature(self):
        self.write("a.py", "def f(first, second):\n    return first\n")
        self.write("b.py", "from a import f\nf(1, 2)\n")
        output = await self.edit(
            "a.py", "(first, second)", "(\n    first,\n    second,\n)"
        )
        self.assertNotIn("b.py", output)

    async def test_nothing_is_said_when_nobody_uses_it(self):
        self.write("a.py", "def f(x):\n    return x\n")
        output = await self.edit("a.py", "(x)", "(y)")
        self.assertNotIn("signature", output)

    async def test_uses_in_the_same_file_count(self):
        self.write("a.py", "def f(x):\n    return x\n\nprint(f(1))\n")
        output = await self.edit("a.py", "def f(x)", "def f(x, y)")
        self.assertIn("a.py\n     4| print(f(1))", output)

    async def test_a_constructor_is_used_by_the_name_of_its_class(self):
        self.write("a.py", "class Cat:\n    def __init__(self, name):\n        pass\n")
        self.write("b.py", "from a import Cat\nCat('Tom')\n")
        output = await self.edit("a.py", "(self, name)", "(self, name, age)")
        self.assertIn("     2| Cat('Tom')", output)

    async def test_other_code_with_the_same_name_is_kept_apart(self):
        self.write("shop/cart.py", "class Cart:\n    def run(self):\n        pass\n")
        self.write("shop/till.py", "from shop.cart import Cart\nCart().run()\n")
        self.write("game/dog.py", "class Dog:\n    def run(self):\n        pass\n")
        output = await self.edit("shop/cart.py", "run(self)", "run(self, fast)")
        self.assertIn("shop/till.py\n     2| Cart().run()", output)
        self.assertIn("without importing this file: game/dog.py", output)

    async def test_an_object_passed_on_by_another_file(self):
        """agent.py never imports the detector: it gets one from the session."""
        self.write("context/__init__.py", "")
        self.write("context/detector.py", DETECTOR)
        self.write(
            "agent/session.py",
            "from context.detector import (\n    LoopDetector,\n)\n"
            "class Session:\n    detector = LoopDetector()\n",
        )
        self.write(
            "agent/agent.py",
            "from .session import Session\n\nSession().detector.check(3)\n",
        )
        output = await self.edit("context/detector.py", "limit)", "limit, strict)")
        self.assertIn("agent/agent.py\n     3| Session().detector.check(3)", output)
        self.assertNotIn("without importing", output)

    async def test_names_passed_on_by_a_package(self):
        self.write("src/shop/__init__.py", "from .cart import total\n")
        self.write("src/shop/cart.py", "def total(items):\n    return 0\n")
        self.write("src/main.py", "from shop import total\ntotal([])\n")
        output = await self.edit("src/shop/cart.py", "(items)", "(items, tax)")
        self.assertIn("src/main.py\n     2| total([])", output)

    async def test_javascript_and_typescript_imports(self):
        self.write("web/lib/api.ts", "export function load(id: string) { return id }\n")
        callers = {
            "web/pages/a.tsx": "import { load } from '../lib/api'\nload('1')\n",
            "web/pages/b.js": "const { load } = require('../lib/api.js')\nload('1')\n",
            "web/pages/c.ts": "import {\n  load,\n} from '@/lib/api'\nload('1')\n",
            "web/pages/d.vue": "<script>\nexport { load } from '~/lib/api'\nload('1')\n",
            "web/lib/index.ts": "export * from './api'\n",
            "web/pages/e.jsx": "import { load } from '../lib'\nload('1')\n",
        }
        for path, text in callers.items():
            self.write(path, text)
        self.write("other/x.js", "function load() {}\nload()\n")
        output = await self.edit(
            "web/lib/api.ts", "(id: string)", "(id: string, fresh: boolean)"
        )
        likely, _, unlikely = output.partition("without importing this file:")
        for path in callers:
            if path != "web/lib/index.ts":
                self.assertIn(path, likely)
        self.assertIn("other/x.js", unlikely)

    async def test_other_languages_go_by_name(self):
        self.write("a.go", "package a\nfunc Load(id int) int { return id }\n")
        self.write("b.go", "package a\nfunc main() { Load(1) }\n")
        output = await self.edit("a.go", "(id int)", "(id int, fresh bool)")
        self.assertIn("b.go\n     2| func main() { Load(1) }", output)

    async def test_the_note_stays_short_and_hides_nothing(self):
        self.write("a.py", "def f(x):\n    return x\n")
        for n in range(60):
            self.write(f"uses/u{n:02}.py", "from a import f\n" + "f(1)\n" * 50)
        output = await self.edit("a.py", "(x)", "(x, y)")
        self.assertLess(len(output), 3_000)
        self.assertIn("60 files", output)
        self.assertIn("grep", output)

    async def test_an_overload_that_is_added_changes_nothing(self):
        self.write("A.java", "class A {\n  int f(int a) { return a; }\n}\n")
        self.write("B.java", "class B { int g(A a) { return a.f(1); } }\n")
        output = await self.edit(
            "A.java", "}\n}", "}\n  int f(long a) { return 1; }\n}"
        )
        self.assertNotIn("B.java", output)

    async def test_functions_inside_functions_are_private(self):
        self.write("a.py", "def f():\n    def step(x):\n        return x\n    return step(1)\n")
        self.write("b.py", "import a\ndef step(): pass\n")
        output = await self.edit("a.py", "def step(x)", "def step(x, y=1)")
        self.assertNotIn("b.py", output)

    async def test_write_file_says_it_too(self):
        self.write("a.py", "def f(x):\n    return x\n")
        self.write("b.py", "from a import f\nf(1)\n")
        result = await self.invoke(
            "write_file", {"path": "a.py", "content": "def g():\n    pass\n"}, answer=True
        )
        self.assertIn("f: removed", result.output)

    async def test_ignored_files_and_secrets_are_not_shown(self):
        subprocess.run(["git", "init", "-q"], cwd=self.cwd, check=True)
        self.write(".gitignore", "build/\n")
        self.write("a.py", "def f(x):\n    return x\n")
        self.write("build/b.py", "from a import f\nf(1)\n")
        self.write(".env", "f=secret\n")
        output = await self.edit("a.py", "(x)", "(x, y)")
        self.assertNotIn("signature", output)

    async def test_an_edit_never_fails_because_of_the_note(self):
        self.write("a.py", "def f(x):\n    return x\n")
        with mock.patch("tools.search.usages.list_files", side_effect=OSError("boom")), self.assertLogs(level="WARNING"):
            output = await self.edit("a.py", "(x)", "(x, y)")
        self.assertIn("Edited", output)
        with mock.patch.dict("sys.modules", {"codeindex.parser": None}):
            await self.edit("a.py", "(x, y)", "(x)")
