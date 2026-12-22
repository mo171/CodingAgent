import shutil
import subprocess
from unittest import mock

from tests.helpers import AgentTestCase
from utils.files import FileKind, classify, glob_to_regex, list_files


class FileTestCase(AgentTestCase):
    def write(self, path: str, content: str = "x\n") -> None:
        file = self.cwd / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content, encoding="utf-8")

    def git(self, *arguments: str, folder: str = ".") -> None:
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
            + ["-c", "protocol.file.allow=always", *arguments],
            cwd=self.cwd / folder,
            check=True,
            capture_output=True,
        )

    def listed(self, folder: str = ".") -> set[str]:
        files = list_files(self.cwd / folder)
        self.assertEqual(len(files), len(set(files)))
        return set(files)


class ListFilesTests(FileTestCase):
    def test_git_decides_what_belongs_to_the_project(self):
        self.git("init", "-q")
        self.write(".gitignore", "dist/\n*.log\n")
        for path in ("src/a.py", "dist/a.js", "b.log", ".github/ci.yml"):
            self.write(path)
        self.assertEqual(self.listed(), {".gitignore", "src/a.py", ".github/ci.yml"})
        self.assertEqual(self.listed("src"), {"a.py"})

    def test_an_ignored_folder_is_listed_when_it_is_named(self):
        self.git("init", "-q")
        self.write(".gitignore", "dist/\n")
        self.write("dist/a.js")
        self.assertEqual(self.listed("dist"), {"a.js"})

    def test_a_folder_that_contains_repositories(self):
        self.write("notes.txt")
        for name in ("one", "two"):
            self.write(f"{name}/.gitignore", "build/\n")
            self.write(f"{name}/a.py")
            self.write(f"{name}/build/b.js")
            self.git("init", "-q", folder=name)
        self.assertEqual(
            self.listed(),
            {"notes.txt", "one/.gitignore", "one/a.py", "two/.gitignore", "two/a.py"},
        )

    def test_a_repository_inside_a_repository(self):
        self.git("init", "-q")
        self.write("a.py")
        self.write("inner/.gitignore", "secret.py\n")
        self.write("inner/b.py")
        self.write("inner/secret.py")
        self.git("init", "-q", folder="inner")
        self.assertEqual(self.listed(), {"a.py", "inner/.gitignore", "inner/b.py"})

    def test_submodules(self):
        self.write("library/b.py")
        self.git("init", "-q", folder="library")
        self.git("add", ".", folder="library")
        self.git("commit", "-qm", "1", folder="library")
        self.write("app/a.py")
        self.git("init", "-q", folder="app")
        url = (self.cwd / "library").as_posix()
        self.git("submodule", "add", "-q", url, "lib", folder="app")
        self.assertEqual(self.listed("app"), {".gitmodules", "a.py", "lib/b.py"})

    def test_a_submodule_that_was_never_downloaded(self):
        self.git("init", "-q")
        self.write("a.py")
        self.write(".gitmodules", '[submodule "lib"]\n\tpath = lib\n\turl = x\n')
        entry = f"160000,{'1' * 40},lib"
        self.git("update-index", "--add", "--cacheinfo", entry)
        (self.cwd / "lib").mkdir()
        self.assertEqual(self.listed(), {".gitmodules", "a.py"})
        self.assertEqual(self.listed("lib"), set())

    def test_without_git(self):
        for path in ("a.py", "node_modules/x.js", ".cache/y", ".github/ci.yml", ".env"):
            self.write(path)
        with mock.patch.object(shutil, "which", return_value=None):
            self.assertEqual(self.listed(), {"a.py", ".github/ci.yml", ".env"})


class ClassifyTests(AgentTestCase):
    def test_kinds(self):
        cases = {
            FileKind.CODE: "src/a.py contest.js latest/run.go Dockerfile x.unknown env.py",
            FileKind.TEST: "tests/helpers.py src/__tests__/a.js test_a.py a.test.ts a_test.go",
            FileKind.DOCS: "README.md docs/a.rst LICENSE notes.txt",
            FileKind.CONFIG: "a.yml package.json pyproject.toml .env.example .gitignore",
            FileKind.DATA: "a.csv a.ipynb logo.svg package-lock.json uv.lock a.log",
            FileKind.GENERATED: "a.js.map a.min.js dist/a.js app/.next/x.js node_modules/a.js",
            FileKind.SECRET: ".env .env.local db/mariadb.env server.pem id_rsa .npmrc "
            ".ai-agent/config.toml",
        }
        for kind, paths in cases.items():
            for path in paths.split():
                with self.subTest(path):
                    self.assertEqual(classify(path), kind)


class GlobTests(AgentTestCase):
    def test_patterns(self):
        cases = [
            ("*.py", "src/deep/a.py", True),
            ("*.py", "a.pyc", False),
            ("*.{ts,tsx}", "src/a.tsx", True),
            ("src/*.py", "src/a.py", True),
            ("src/*.py", "src/deep/a.py", False),
            ("src/**/*.py", "src/a.py", True),
            ("src/**/*.py", "src/x/y/a.py", True),
            ("**/a.py", "a.py", True),
            ("src/**", "src/x/a.py", True),
            ("./src/*.py", "src/a.py", True),
            ("a?.py", "ab.py", True),
            ("[ab].py", "b.py", True),
            ("a+b.py", "a+b.py", True),
            ("[", "[", True),
        ]
        for pattern, path, expected in cases:
            with self.subTest(pattern, path=path):
                found = glob_to_regex(pattern).fullmatch(path) is not None
                self.assertEqual(found, expected)
