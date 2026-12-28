import contextlib
import inspect
import io
import logging
import unittest
from importlib import import_module
from pathlib import Path
from unittest.mock import patch

from tools.mcp_adapter import fineract_client

MODULES = sorted(file.stem for file in Path("tools/domains").glob("*.py") if file.stem != "__init__")
NAMES = {"name_query", "firstname", "lastname", "fullName"}
AMOUNTS = {"amount", "principal", "fee_amount"}
# Their messages named no id before either, or there was none.
WITHOUT_ID = {"create_journal_entry", "create_client", "create_group", "create_center", "delete_client", "delete_loan"}

NAME, AMOUNT = "Xochitl", 48151.0
ANSWER = {"id": 1, "resourceId": 1, "status": {"value": "Active"}, "displayName": NAME, "name": NAME}
ANSWER |= {"summary": {"accountBalance": AMOUNT, "totalOutstanding": AMOUNT}}


def get_tools():
    for module_name in MODULES:
        module = import_module(f"tools.domains.{module_name}")
        for name, tool in list(vars(module).items()):
            function = getattr(tool, "func", None)
            if callable(function) and function.__module__ == module.__name__:
                yield f"{module_name}.{name}", function


def fill_in(tool, function):
    """Every argument, with a name or an amount that can be found again, and its ids."""
    arguments, ids = {}, {}
    for name, parameter in inspect.signature(function).parameters.items():
        kind = str(parameter.annotation)
        if name in NAMES or (name == "name" and tool.startswith(("clients.", "groups."))):
            arguments[name] = NAME
        elif name in AMOUNTS:
            arguments[name] = AMOUNT
        elif name in ("credits", "debits"):
            arguments[name] = [{"glAccountId": 5, "amount": AMOUNT}]
        elif name.endswith("_id") and "int" in kind:
            arguments[name] = ids[name] = 70001 + len(ids)
        elif parameter.default is not parameter.empty:
            continue
        else:
            arguments[name] = "x" if "str" in kind else [] if "list" in kind.lower() else 1
    return arguments, ids


class Check(unittest.TestCase):
    def use(self, function, arguments):
        """Returns what went to stdout, what was logged, and what went to stderr."""
        logged, out, err = io.StringIO(), io.StringIO(), io.StringIO()
        handler = logging.StreamHandler(logged)
        root = logging.getLogger()
        level = root.level
        root.addHandler(handler)
        root.setLevel(logging.DEBUG)
        try:
            with (
                contextlib.redirect_stdout(out),
                contextlib.redirect_stderr(err),
                patch.object(fineract_client, "execute_get", return_value=ANSWER),
                patch.object(fineract_client, "execute_post", return_value=ANSWER),
                patch.object(fineract_client, "execute_put", return_value=ANSWER),
                patch.object(fineract_client, "execute_delete", return_value=ANSWER),
                contextlib.suppress(Exception),
            ):
                function(**arguments)
        finally:
            root.removeHandler(handler)
            root.setLevel(level)
        return out.getvalue(), logged.getvalue(), err.getvalue()

    def test_no_tool_writes_to_stdout(self):
        called = 0
        for tool, function in get_tools():
            called += 1
            with self.subTest(tool):
                out, _, _ = self.use(function, fill_in(tool, function)[0])
                self.assertEqual(out, "")
        self.assertGreater(called, 60)

    def test_the_messages_are_logged_with_their_ids(self):
        for tool, function in get_tools():
            required = {
                name
                for name, parameter in inspect.signature(function).parameters.items()
                if parameter.default is parameter.empty
            }
            arguments, ids = fill_in(tool, function)
            wanted = [id for name, id in ids.items() if name in required][:1]
            if wanted and tool.partition(".")[2] not in WITHOUT_ID:
                with self.subTest(tool):
                    _, logged, _ = self.use(function, arguments)
                    self.assertIn(str(wanted[0]), logged)

    def test_names_and_search_texts_are_not_logged(self):
        for tool, function in get_tools():
            with self.subTest(tool):
                _, *shown = self.use(function, fill_in(tool, function)[0])
                self.assertNotIn(NAME.lower(), "".join(shown).lower())

    def test_amounts_are_not_logged(self):
        for tool, function in get_tools():
            with self.subTest(tool):
                _, *shown = self.use(function, fill_in(tool, function)[0])
                self.assertNotIn(str(int(AMOUNT)), "".join(shown).replace(",", ""))


if __name__ == "__main__":
    unittest.main()
