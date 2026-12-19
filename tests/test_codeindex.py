import unittest

from codeindex.parser import MAX_CHUNK_CHARS, parse_code

# For every language: code, and the symbols it must give as
# (kind, qualified name, first line, last line).
LANGUAGES = {
    "a.py": (
        "import os\n"
        "\n"
        "class Dog(Animal):\n"
        "    @property\n"
        "    def name(self) -> str:\n"
        "        return 'x'\n"
        "\n"
        "async def main():\n"
        "    def inner():\n"
        "        pass\n",
        [
            ("class", "Dog", 3, 6),
            ("method", "Dog.name", 4, 6),
            ("function", "main", 8, 10),
            ("function", "main.inner", 9, 10),
        ],
    ),
    "a.js": (
        "export class Dog {\n"
        "  bark() {}\n"
        "  onClick = () => {}\n"
        "}\n"
        "const add = (a, b) => {\n"
        "  return a + b\n"
        "}\n"
        "export default function run() {}\n"
        "const five = 5\n",
        [
            ("class", "Dog", 1, 4),
            ("method", "Dog.bark", 2, 2),
            ("method", "Dog.onClick", 3, 3),
            ("function", "add", 5, 7),
            ("function", "run", 8, 8),
        ],
    ),
    "a.ts": (
        "interface Shape {\n"
        "  area(): number\n"
        "}\n"
        "type Id = string\n"
        "enum Color { Red }\n"
        "abstract class Base {\n"
        "  private go(): void {}\n"
        "}\n"
        "const cast = <string>value\n",
        [
            ("interface", "Shape", 1, 3),
            ("method", "Shape.area", 2, 2),
            ("type", "Id", 4, 4),
            ("enum", "Color", 5, 5),
            ("class", "Base", 6, 8),
            ("method", "Base.go", 7, 7),
        ],
    ),
    "a.tsx": (
        "export const Button = ({ label }: Props) => (\n"
        "  <button>{label}</button>\n"
        ")\n",
        [("function", "Button", 1, 3)],
    ),
    "A.java": (
        "class Dog {\n"
        "  Dog() {}\n"
        "  int run(int x) { return 1; }\n"
        "}\n"
        "interface Pet { void go(); }\n"
        "enum Color { RED }\n"
        "record Point(int x) {}\n",
        [
            ("class", "Dog", 1, 4),
            ("method", "Dog.Dog", 2, 2),
            ("method", "Dog.run", 3, 3),
            ("interface", "Pet", 5, 5),
            ("method", "Pet.go", 5, 5),
            ("enum", "Color", 6, 6),
            ("class", "Point", 7, 7),
        ],
    ),
    "a.go": (
        "package main\n"
        "type Dog struct {\n"
        "  Age int\n"
        "}\n"
        "type Pet interface { Go() }\n"
        "func (d *Dog) Run(x int) int {\n"
        "  return 1\n"
        "}\n"
        "func main() {}\n",
        [
            ("type", "Dog", 2, 4),
            ("type", "Pet", 5, 5),
            ("method", "Dog.Run", 6, 8),
            ("function", "main", 9, 9),
        ],
    ),
    "a.rs": (
        "struct Dog { age: i32 }\n"
        "enum Color { Red }\n"
        "trait Pet { fn go(&self); }\n"
        "impl Pet for Dog {\n"
        "  fn go(&self) {}\n"
        "}\n"
        "mod inner { fn run() {} }\n",
        [
            ("struct", "Dog", 1, 1),
            ("enum", "Color", 2, 2),
            ("trait", "Pet", 3, 3),
            ("method", "Pet.go", 3, 3),
            ("impl", "Dog", 4, 6),
            ("method", "Dog.go", 5, 5),
            ("module", "inner", 7, 7),
            ("function", "inner.run", 7, 7),
        ],
    ),
    "a.c": (
        "struct Dog { int age; };\n"
        "typedef struct { int x; } Point;\n"
        "enum Color { RED };\n"
        "static char *name(int a) {\n"
        "  return 0;\n"
        "}\n"
        "struct Dog make(struct Dog d) { return d; }\n",
        [
            ("struct", "Dog", 1, 1),
            ("type", "Point", 2, 2),
            ("enum", "Color", 3, 3),
            ("function", "name", 4, 6),
            ("function", "make", 7, 7),
        ],
    ),
    "a.cpp": (
        "namespace zoo {\n"
        "class Dog {\n"
        "  int run() { return 1; }\n"
        "};\n"
        "}\n"
        "int zoo::Dog::bark() { return 2; }\n"
        "template <class T>\n"
        "T same(T x) { return x; }\n",
        [
            ("module", "zoo", 1, 5),
            ("class", "zoo.Dog", 2, 4),
            ("method", "zoo.Dog.run", 3, 3),
            ("method", "zoo.Dog.bark", 6, 6),
            ("function", "same", 7, 8),
        ],
    ),
    "a.cs": (
        "namespace Zoo {\n"
        "  class Dog {\n"
        "    int Run(int x) { return 1; }\n"
        "    int Age { get; set; }\n"
        "  }\n"
        "  interface IPet { void Go(); }\n"
        "  struct Point {}\n"
        "  enum Color { Red }\n"
        "}\n",
        [
            ("module", "Zoo", 1, 9),
            ("class", "Zoo.Dog", 2, 5),
            ("method", "Zoo.Dog.Run", 3, 3),
            ("interface", "Zoo.IPet", 6, 6),
            ("method", "Zoo.IPet.Go", 6, 6),
            ("struct", "Zoo.Point", 7, 7),
            ("enum", "Zoo.Color", 8, 8),
        ],
    ),
    "a.rb": (
        "module Zoo\n"
        "  class Dog < Animal\n"
        "    def run(x)\n"
        "      1\n"
        "    end\n"
        "    def self.make; end\n"
        "  end\n"
        "end\n",
        [
            ("module", "Zoo", 1, 8),
            ("class", "Zoo.Dog", 2, 7),
            ("method", "Zoo.Dog.run", 3, 5),
            ("method", "Zoo.Dog.make", 6, 6),
        ],
    ),
    "a.php": (
        "<?php\n"
        "class Dog {\n"
        "  function run($x) { return 1; }\n"
        "}\n"
        "interface Pet { function go(); }\n"
        "trait Loud {}\n"
        "function main() {}\n",
        [
            ("class", "Dog", 2, 4),
            ("method", "Dog.run", 3, 3),
            ("interface", "Pet", 5, 5),
            ("method", "Pet.go", 5, 5),
            ("trait", "Loud", 6, 6),
            ("function", "main", 7, 7),
        ],
    ),
    "a.kt": (
        "class Dog(val age: Int) {\n"
        "    fun run(x: Int): Int {\n"
        "        return 1\n"
        "    }\n"
        "}\n"
        "interface Pet {\n"
        "    fun go()\n"
        "}\n"
        "object Zoo {\n"
        "    fun open() = 1\n"
        "}\n"
        "fun main() {}\n",
        [
            ("class", "Dog", 1, 5),
            ("method", "Dog.run", 2, 4),
            ("class", "Pet", 6, 8),
            ("method", "Pet.go", 7, 7),
            ("class", "Zoo", 9, 11),
            ("method", "Zoo.open", 10, 10),
            ("function", "main", 12, 12),
        ],
    ),
}


class ParserTests(unittest.TestCase):
    def test_symbols_of_every_language(self):
        for name, (code, expected) in LANGUAGES.items():
            for ending in ("\n", "\r\n"):
                with self.subTest(name, ending=ending):
                    parsed = parse_code(name, code.replace("\n", ending).encode())
                    found = [
                        (s.kind, s.qualified_name, s.start_line, s.end_line)
                        for s in parsed.symbols
                    ]
                    self.assertEqual(found, expected)

    def test_signatures_leave_out_the_body(self):
        cases = {
            "a.py": ("def add(\n    a: int,\n    b=1,\n) -> int:\n    return 1\n",
                     "def add( a: int, b=1, ) -> int"),
            "a.ts": ("function f(a: string): void {\n  go()\n}\n",
                     "function f(a: string): void"),
            "b.ts": ("const f = async (a) => {\n  go()\n}\n", "f = async (a) =>"),
            "a.go": ("func (d *Dog) Run() int { return 1 }\n", "func (d *Dog) Run() int"),
            "a.kt": ("fun run(x: Int): Int {\n    return 1\n}\n", "fun run(x: Int): Int"),
        }
        for name, (code, expected) in cases.items():
            with self.subTest(name):
                symbol = parse_code(name, code.encode()).symbols[0]
                self.assertEqual(symbol.signature, expected)

    def test_broken_code_still_gives_the_healthy_parts(self):
        code = b"def good():\n    return 1\n\ndef broken(:\n\nclass Fine:\n    x = 1\n"
        names = [s.name for s in parse_code("a.py", code).symbols]
        self.assertIn("good", names)
        self.assertIn("Fine", names)

    def test_text_that_is_not_utf8(self):
        parsed = parse_code("a.py", "# café\ndef f():\n    pass\n".encode("latin-1"))
        self.assertEqual(parsed.symbols[0].name, "f")

    def test_an_empty_file(self):
        self.assertEqual(parse_code("a.py", b"").chunks, [])


class ChunkTests(unittest.TestCase):
    CODE = (
        "import os\n"  # 1
        "LIMIT = 5\n"
        "\n"
        "class Dog:\n"  # 4
        '    """A good dog."""\n'
        "    legs = 4\n"
        "\n"
        "    # Makes noise\n"  # 8
        "    def bark(self):\n"
        "        return 'woof'\n"
        "\n"
        "def main():\n"  # 12
        "    Dog().bark()\n"
    )

    def chunks(self, code=None, name="a.py"):
        parsed = parse_code(name, (code or self.CODE).encode())
        return {(c.symbol, c.start_line, c.end_line): c.text for c in parsed.chunks}

    def test_one_chunk_for_each_function_and_one_for_the_rest(self):
        self.assertEqual(
            sorted(self.chunks()),
            [("", 1, 2), ("Dog", 4, 10), ("Dog.bark", 8, 10), ("main", 12, 13)],
        )

    def test_a_class_chunk_shows_its_methods_without_their_code(self):
        text = self.chunks()[("Dog", 4, 10)]
        self.assertIn("A good dog", text)
        self.assertIn("legs = 4", text)
        self.assertIn("def bark(self)", text)
        self.assertNotIn("woof", text)

    def test_comments_above_a_function_belong_to_it(self):
        self.assertIn("Makes noise", self.chunks()[("Dog.bark", 8, 10)])

    def test_every_line_with_code_is_in_some_chunk(self):
        for name, (code, _) in LANGUAGES.items():
            with self.subTest(name):
                parsed = parse_code(name, code.encode())
                covered = {
                    line
                    for chunk in parsed.chunks
                    for line in range(chunk.start_line, chunk.end_line + 1)
                }
                for number, line in enumerate(code.splitlines(), 1):
                    if any(character.isalnum() for character in line):
                        self.assertIn(number, covered, line)

    def test_a_long_function_is_split_between_statements(self):
        body = "".join(
            f"    if x == {n}:\n        go({n})\n        stop({n})\n" for n in range(300)
        )
        chunks = parse_code("a.py", f"def long(x):\n{body}".encode()).chunks

        self.assertGreater(len(chunks), 3)
        self.assertEqual({chunk.symbol for chunk in chunks}, {"long"})
        for before, after in zip(chunks, chunks[1:]):
            self.assertLessEqual(len(before.text), MAX_CHUNK_CHARS)
            self.assertEqual(after.start_line, before.end_line + 1)
            self.assertTrue(after.text.startswith("    if x =="), after.text[:40])

    def test_other_code_files_are_split_by_lines(self):
        code = "\n".join(f"local x{number} = {number}" for number in range(120))
        parsed = parse_code("a.lua", code.encode())
        self.assertEqual(parsed.symbols, [])
        self.assertEqual(parsed.chunks[0].start_line, 1)
        self.assertEqual(parsed.chunks[-1].end_line, 120)
        self.assertGreater(len(parsed.chunks), 1)
