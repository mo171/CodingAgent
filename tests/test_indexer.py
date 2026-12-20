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

    def find(self, name: str, index: CodeIndex | None = None) -> list[str]:
        """Where a name is defined, such as "a.py:run"."""
        files = (index or self.index()).list_symbols()
        return [
            f"{path}:{symbol.qualified_name}"
            for path, symbols in files.items()
            for symbol in symbols
            if symbol.name == name
        ]

    def git(self, *arguments: str) -> None:
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *arguments],
            cwd=self.cwd,
            check=True,
            capture_output=True,
        )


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
        self.write("private.py", "def hunter2():\n    pass\n")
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

    def test_a_folder_that_git_ignores_can_be_opened_itself(self):
        self.git("init", "-q")
        self.write(".gitignore", "vendor/\n")
        self.write("vendor/a.py", "def run():\n    pass\n")
        index = CodeIndex(self.cwd / "vendor", self.database)
        self.assertEqual(self.find("run", index), ["a.py:run"])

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

        self.assertEqual(self.find("run7"), ["7.py:run7"])

    def test_an_index_from_another_version_is_built_again(self):
        self.write("a.py", "def run():\n    pass\n")
        self.index().refresh()
        database = sqlite3.connect(self.database)
        database.execute("DROP TABLE symbols")
        database.execute("PRAGMA user_version = 999")
        database.commit()
        database.close()

        self.assertEqual(self.find("run"), ["a.py:run"])

    def test_code_that_older_versions_stored_is_erased(self):
        database = sqlite3.connect(self.database)
        database.execute("CREATE VIRTUAL TABLE chunk_text USING fts5(text)")
        database.execute("CREATE TABLE chunks (id INTEGER)")
        database.execute("INSERT INTO chunk_text VALUES ('hunter2')")
        database.execute("PRAGMA user_version = 1")
        database.commit()
        database.close()
        self.assertIn(b"hunter2", self.database.read_bytes())

        self.write("a.py", "def run():\n    secret = 'sesame'\n")
        self.assertEqual(self.find("run"), ["a.py:run"])
        self.assertNotIn(b"hunter2", self.database.read_bytes())
        self.assertNotIn(b"sesame", self.database.read_bytes())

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
            [
                self.find("run", get_code_index(self.config(cwd=folder)))
                for folder in (self.cwd, other)
            ],
            [["a.py:run"], []],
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
