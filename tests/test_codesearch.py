from concurrent.futures import ThreadPoolExecutor
import os
import shutil
import sqlite3
import subprocess
from unittest import mock

from codeindex import indexer
from codeindex.indexer import CodeIndex, get_code_index
from tests.helpers import AgentTestCase


class IndexTestCase(AgentTestCase):
    def setUp(self):
        super().setUp()
        self.database = self.data / "index.db"

    def index(self) -> CodeIndex:
        return CodeIndex(self.cwd, self.database)

    def write(self, path: str, code: str) -> None:
        file = self.cwd / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(code, encoding="utf-8")

    def find(self, query: str, **options) -> list[str]:
        """The places a search returns, such as "a.py:run"."""
        results = self.index().search(query, **options)
        return [f"{result.path}:{result.symbol}" for result in results]

    def git(self, *arguments: str) -> None:
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *arguments],
            cwd=self.cwd,
            check=True,
            capture_output=True,
        )


class SearchTests(IndexTestCase):
    def test_names_match_however_they_are_written(self):
        self.write("a.py", "def check_for_loop():\n    pass\n")
        self.write("b.js", "function checkForLoop() {\n  return 1\n}\n")
        self.write("c.py", "def unrelated():\n    pass\n")

        for query in ("check_for_loop", "checkForLoop", "check loop", "checking loops"):
            with self.subTest(query):
                self.assertEqual(
                    set(self.find(query)), {"a.py:check_for_loop", "b.js:checkForLoop"}
                )

    def test_camel_case_inside_the_code_is_found_by_its_words(self):
        self.write("a.js", "function go() {\n  return userAccountBalance\n}\n")
        self.assertEqual(self.find("account balance"), ["a.js:go"])

    def test_definitions_come_before_uses(self):
        self.write("a.py", "def use():\n    load()\n    load()\n    load()\n    load()\n")
        self.write("z.py", "def load():\n    return 1\n")
        self.assertEqual(self.find("load")[0], "z.py:load")
        self.assertEqual(self.find("where is load defined")[0], "z.py:load")

    def test_the_code_comes_before_its_tests(self):
        code = "def {}():\n    'parse the date'\n    parse = date = 1\n"
        self.write("tests/test_dates.py", code.format("test_parse"))
        self.write("zzz.py", code.format("parse_date"))

        self.assertEqual(self.find("parse the date")[0], "zzz.py:parse_date")
        self.assertEqual(
            self.find("test for parse date")[0], "tests/test_dates.py:test_parse"
        )

    def test_any_text_is_a_valid_query(self):
        self.write("a.py", "def run():\n    pass\n")
        for query in ('"', "run*", "AND", "run AND OR NOT (", "name:run", "-", "'; --", ""):
            with self.subTest(query):
                self.find(query)
        self.assertEqual(self.find('"run" ('), ["a.py:run"])

    def test_common_words_do_not_hide_the_useful_one(self):
        self.write("a.py", "def a():\n    'where is the one that we use in it'\n")
        self.write("b.py", "def retry():\n    pass\n")
        self.assertEqual(self.find("where is it that we retry")[0], "b.py:retry")

    def test_limit_and_folder(self):
        for number in range(5):
            self.write(f"src/{number}.py", "def run():\n    pass\n")
        self.write("srcs/a.py", "def run():\n    pass\n")

        self.assertEqual(len(self.find("run", limit=2)), 2)
        self.assertEqual(len(self.find("run", path="src")), 5)
        self.assertEqual(self.find("run", path="src/3.py"), ["src/3.py:run"])
        self.assertEqual(len(self.find("run", path=".")), 6)


class RefreshTests(IndexTestCase):
    def test_only_changed_files_are_read_again(self):
        self.write("a.py", "def a(): pass\n")
        self.write("b.py", "def original(): pass\n")
        self.index().refresh()

        self.write("b.py", "def changed(): pass\n")
        with mock.patch.object(
            indexer, "parse_code", wraps=indexer.parse_code
        ) as parse:
            self.assertEqual(self.find("changed"), ["b.py:changed"])
            self.index().refresh()

        self.assertEqual([call.args[0] for call in parse.call_args_list], ["b.py"])
        self.assertEqual(self.find("original"), [])

    def test_a_file_that_was_only_touched_is_not_parsed_again(self):
        self.write("a.py", "def a(): pass\n")
        self.index().refresh()
        os.utime(self.cwd / "a.py", (1, 1))
        with mock.patch.object(indexer, "parse_code") as parse:
            self.index().refresh()
        parse.assert_not_called()

    def test_deleted_and_renamed_files(self):
        self.write("a.py", "def run():\n    pass\n")
        self.write("b.py", "def stop():\n    pass\n")
        self.assertEqual(self.find("run"), ["a.py:run"])

        (self.cwd / "a.py").rename(self.cwd / "c.py")
        (self.cwd / "b.py").unlink()

        self.assertEqual(self.find("run"), ["c.py:run"])
        self.assertEqual(self.find("stop"), [])

    def test_switching_branches(self):
        self.git("init", "-q", "-b", "main")
        self.write("a.py", "def on_main():\n    pass\n")
        self.git("add", ".")
        self.git("commit", "-qm", "1")
        self.git("checkout", "-qb", "other")
        self.write("a.py", "def on_other():\n    pass\n")
        self.git("commit", "-qam", "2")
        self.assertEqual(self.find("on_other"), ["a.py:on_other"])

        self.git("checkout", "-q", "main")
        self.assertEqual(self.find("on_main"), ["a.py:on_main"])

    def test_ignored_and_secret_files_are_never_stored(self):
        self.git("init", "-q")
        self.write(".gitignore", "private.py\n")
        self.write("private.py", "hunter2 = 1\n")
        self.write(".env", "API_KEY=hunter2\n")
        self.write(".ai-agent/config.toml", "api_key = 'hunter2'\n")
        self.write("settings.json", '{"password": "hunter2"}')
        self.write("new.py", "def run():\n    pass\n")  # not added to git yet

        self.assertEqual(self.find("hunter2"), [])
        self.assertEqual(self.find("run"), ["new.py:run"])
        self.assertNotIn(b"hunter2", self.database.read_bytes())

    def test_generated_folders_are_skipped_without_git(self):
        self.write("node_modules/x/a.js", "function run() {\n}\n")
        self.write("src/a.js", "function run() {\n}\n")
        self.assertEqual(self.find("run"), ["src/a.js:run"])

    def test_a_folder_that_git_ignores_can_be_searched_itself(self):
        self.git("init", "-q")
        self.write(".gitignore", "vendor/\n")
        self.write("vendor/a.py", "def run():\n    pass\n")
        index = CodeIndex(self.cwd / "vendor", self.database)
        self.assertEqual([r.path for r in index.search("run")], ["a.py"])

    def test_without_git_installed(self):
        self.write("a.py", "def run():\n    pass\n")
        with mock.patch.object(shutil, "which", return_value=None):
            self.assertEqual(self.find("run"), ["a.py:run"])

    def test_files_that_are_not_worth_reading(self):
        self.write("binary.py", "def run():\0\n")
        self.write("bundle.js", "function run(){" + "a();" * 5000 + "}\n")
        self.write("huge.py", "def run():\n    pass\n" + "x = 1\n" * 200_000)
        self.write("ok.py", "def run():\n    pass\n")
        self.assertEqual(self.find("run"), ["ok.py:run"])

    def test_links_are_not_followed_out_of_the_project(self):
        (self.data / "secret.py").write_text("def hunter2(): pass\n", encoding="utf-8")
        try:
            (self.cwd / "link.py").symlink_to(self.data / "secret.py")
        except OSError:
            self.skipTest("this account may not create links")
        self.assertEqual(self.find("hunter2"), [])


class DatabaseTests(IndexTestCase):
    def test_a_damaged_index_is_built_again(self):
        self.write("a.py", "def run():\n    pass\n")
        self.database.write_bytes(b"this is not a database" * 500)
        self.assertEqual(self.find("run"), ["a.py:run"])

    def test_damage_in_the_middle_of_the_index_is_repaired_too(self):
        for number in range(50):
            self.write(f"{number}.py", f"def run{number}():\n    pass\n")
        self.index().refresh()
        content = bytearray(self.database.read_bytes())
        content[4096:] = b"\xff" * (len(content) - 4096)
        self.database.write_bytes(content)

        self.assertEqual(self.find("run7")[0], "7.py:run7")

    def test_an_index_from_another_version_is_built_again(self):
        self.write("a.py", "def run():\n    pass\n")
        self.index().refresh()
        database = sqlite3.connect(self.database)
        database.execute("DROP TABLE symbols")
        database.execute("PRAGMA user_version = 999")
        database.commit()
        database.close()

        self.assertEqual(self.find("run"), ["a.py:run"])

    def test_several_agents_at_once(self):
        for number in range(40):
            self.write(f"{number}.py", f"def run{number}():\n    pass\n")

        def search(number: int) -> str:
            # Each has its own CodeIndex, as separate processes would.
            return self.find(f"run{number}")[0]

        with ThreadPoolExecutor(8) as pool:
            found = list(pool.map(search, range(40)))

        self.assertEqual(found, [f"{n}.py:run{n}" for n in range(40)])

    def test_the_index_is_kept_outside_the_project(self):
        self.write("a.py", "def run():\n    pass\n")
        index = get_code_index(self.config())
        index.refresh()

        self.assertEqual([file.name for file in self.cwd.iterdir()], ["a.py"])
        self.assertTrue(index.database.is_relative_to(self.data))
        self.assertIs(index, get_code_index(self.config()))

    def test_two_projects_do_not_mix(self):
        other = self.root / "other"
        other.mkdir()
        self.write("a.py", "def run():\n    pass\n")
        self.assertEqual(
            [len(get_code_index(self.config(cwd=c)).search("run")) for c in (self.cwd, other)],
            [1, 0],
        )


class OutlineTests(IndexTestCase):
    def test_symbols_of_a_folder(self):
        self.write("a.py", "class A:\n    def run(self):\n        pass\n")
        self.write("src/b.py", "def b():\n    pass\n")
        self.write("src/empty.py", "")

        files = self.index().list_symbols("src")

        self.assertEqual(
            {path: [s.name for s in symbols] for path, symbols in files.items()},
            {"src/b.py": ["b"], "src/empty.py": []},
        )
        self.assertEqual(len(self.index().list_symbols(".")), 3)
