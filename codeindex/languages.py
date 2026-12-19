"""Which files are code, and how each language writes its definitions.

To add a language: install its tree-sitter package and add one entry to LANGUAGES.
"""

from dataclasses import dataclass
from functools import lru_cache
import importlib
import logging
from pathlib import PurePath

from tree_sitter import Language, Query

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class LanguageSpec:
    package: str  # the installed module that holds the grammar
    extensions: tuple[str, ...]
    definitions: dict[str, str]  # syntax node -> kind of symbol
    # Patterns for definitions that a node type alone cannot describe.
    extra_query: str = ""
    grammar: str = "language"  # the function in the module


# Symbols that contain others. A function inside one of these is a method.
CONTAINERS = {"class", "interface", "struct", "trait", "impl", "module", "enum", "type"}

_JS_FUNCTIONS = "[(arrow_function) (function_expression) (generator_function)]"
_JAVASCRIPT = {
    "class_declaration": "class",
    "function_declaration": "function",
    "generator_function_declaration": "function",
    "method_definition": "function",
}
_JS_VARIABLE = f"(variable_declarator value: {_JS_FUNCTIONS}) @function"
_TYPESCRIPT = {
    **_JAVASCRIPT,
    "abstract_class_declaration": "class",
    "interface_declaration": "interface",
    "type_alias_declaration": "type",
    "enum_declaration": "enum",
    "internal_module": "module",
    "function_signature": "function",
    "method_signature": "function",
    "abstract_method_signature": "function",
}
_TS_EXTRA = (
    f"{_JS_VARIABLE} (public_field_definition value: {_JS_FUNCTIONS}) @function"
)
# Without a body these are only uses of the type, for example "struct Dog d;".
_C_TYPES = (
    "(struct_specifier body: (_)) @struct (union_specifier body: (_)) @struct "
    "(enum_specifier body: (_)) @enum"
)

LANGUAGES = {
    "python": LanguageSpec(
        "tree_sitter_python",
        (".py", ".pyi"),
        {"class_definition": "class", "function_definition": "function"},
    ),
    "javascript": LanguageSpec(
        "tree_sitter_javascript",
        (".js", ".jsx", ".mjs", ".cjs"),
        _JAVASCRIPT,
        f"{_JS_VARIABLE} (field_definition value: {_JS_FUNCTIONS}) @function",
    ),
    "typescript": LanguageSpec(
        "tree_sitter_typescript",
        (".ts", ".mts", ".cts"),
        _TYPESCRIPT,
        _TS_EXTRA,
        "language_typescript",
    ),
    "tsx": LanguageSpec(
        "tree_sitter_typescript", (".tsx",), _TYPESCRIPT, _TS_EXTRA, "language_tsx"
    ),
    "java": LanguageSpec(
        "tree_sitter_java",
        (".java",),
        {
            "class_declaration": "class",
            "record_declaration": "class",
            "interface_declaration": "interface",
            "annotation_type_declaration": "interface",
            "enum_declaration": "enum",
            "method_declaration": "function",
            "constructor_declaration": "function",
        },
    ),
    "go": LanguageSpec(
        "tree_sitter_go",
        (".go",),
        {
            "type_spec": "type",
            "function_declaration": "function",
            "method_declaration": "function",
        },
    ),
    "rust": LanguageSpec(
        "tree_sitter_rust",
        (".rs",),
        {
            "struct_item": "struct",
            "union_item": "struct",
            "enum_item": "enum",
            "trait_item": "trait",
            "impl_item": "impl",
            "mod_item": "module",
            "type_item": "type",
            "macro_definition": "function",
            "function_item": "function",
            "function_signature_item": "function",
        },
    ),
    "c": LanguageSpec(
        "tree_sitter_c",
        (".c",),
        {"function_definition": "function"},
        f"{_C_TYPES} (type_definition type: (_ body: (_))) @type",
    ),
    "cpp": LanguageSpec(
        "tree_sitter_cpp",
        (".cpp", ".cc", ".cxx", ".h", ".hpp", ".hh", ".hxx"),
        {"function_definition": "function", "namespace_definition": "module"},
        f"{_C_TYPES} (class_specifier body: (_)) @class "
        "(type_definition type: (_ body: (_))) @type",
    ),
    "c_sharp": LanguageSpec(
        "tree_sitter_c_sharp",
        (".cs",),
        {
            "namespace_declaration": "module",
            "class_declaration": "class",
            "record_declaration": "class",
            "struct_declaration": "struct",
            "interface_declaration": "interface",
            "enum_declaration": "enum",
            "method_declaration": "function",
            "constructor_declaration": "function",
            "local_function_statement": "function",
        },
    ),
    "ruby": LanguageSpec(
        "tree_sitter_ruby",
        (".rb", ".rake"),
        {
            "module": "module",
            "class": "class",
            "method": "function",
            "singleton_method": "function",
        },
    ),
    "php": LanguageSpec(
        "tree_sitter_php",
        (".php",),
        {
            "class_declaration": "class",
            "interface_declaration": "interface",
            "trait_declaration": "trait",
            "enum_declaration": "enum",
            "method_declaration": "function",
            "function_definition": "function",
        },
        grammar="language_php",
    ),
    "kotlin": LanguageSpec(
        "tree_sitter_kotlin",
        (".kt", ".kts"),
        {
            "class_declaration": "class",
            "object_declaration": "class",
            "function_declaration": "function",
        },
    ),
}

# Searched by keyword only. Settings and data files are left out on purpose: they
# are where passwords and keys are kept.
PLAIN_CODE_EXTENSIONS = {
    ".astro", ".bash", ".bat", ".clj", ".css", ".dart", ".erl", ".ex", ".exs", ".fs",
    ".groovy", ".hs", ".html", ".jl", ".less", ".lua", ".m", ".ml", ".nim", ".pl",
    ".proto", ".ps1", ".r", ".sass", ".scala", ".scss", ".sh", ".sol", ".sql",
    ".svelte", ".swift", ".vue", ".zig",
}  # fmt: skip

_LANGUAGE_OF = {
    extension: name
    for name, spec in LANGUAGES.items()
    for extension in spec.extensions
}


def language_of(path: str) -> str | None:
    """The name of a supported language, or None."""
    return _LANGUAGE_OF.get(PurePath(path).suffix.lower())


def is_code_file(path: str) -> bool:
    extension = PurePath(path).suffix.lower()
    return extension in _LANGUAGE_OF or extension in PLAIN_CODE_EXTENSIONS


@lru_cache(maxsize=None)
def load_grammar(name: str) -> tuple[Language, Query] | None:
    """The grammar and the query that finds its definitions."""
    spec = LANGUAGES[name]
    try:
        module = importlib.import_module(spec.package)
        language = Language(getattr(module, spec.grammar)())
    except (ImportError, AttributeError, ValueError) as e:
        # One missing package must not stop the others.
        logger.warning(f"No parser for {name}, its files are split by lines: {e}")
        return None

    patterns = [f"({node}) @{kind}" for node, kind in spec.definitions.items()]
    return language, Query(language, "\n".join([*patterns, spec.extra_query]))
