import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path("mifos-agent").resolve()))
from fineract_skill import client as skill_client
from fineract_skill import get_tool, list_tools


def charge(id, name, to, active=True):
    return {"id": id, "name": name, "active": active, "chargeAppliesTo": {"value": to}} | {
        "chargeTimeType": {"value": "Specified due date"}, "amount": 5
    }


CHOICES = {
    "loanproducts": [{"id": 71, "name": "Micro loan"}, {"id": 72, "name": "Harvest loan"}],
    "savingsproducts": [{"id": 81, "name": "Passbook"}, {"id": 82, "name": "Youth saver"}],
    "offices": [{"id": 31, "name": "Head office"}, {"id": 32, "name": "Oaxaca"}],
    "charges": [
        charge(41, "Card fee", "Savings"),
        charge(42, "Statement fee", "Savings"),
        charge(43, "Old fee", "Savings", active=False),
        charge(44, "Late fee", "Loan"),
    ],
    "clients/template": {"narrations": [{"id": 91, "name": "Moved away"}, {"id": 92, "name": "Deceased"}]},
    "codes": [{"id": 5, "name": "ClientClosureReason"}],
    "codes/5/codevalues": [
        {"id": 91, "name": "Moved away", "active": True}, {"id": 92, "name": "Deceased", "active": True}
    ],
}
LOAN = {"principal": 1000, "months": 6}


class Check(unittest.TestCase):
    def setUp(self):
        self.sent = []
        real = httpx.Client

        def make(*arguments, **options):
            return real(*arguments, **(options | {"transport": httpx.MockTransport(self.answer)}))

        patcher = patch.object(skill_client.httpx, "Client", make)
        patcher.start()
        self.addCleanup(patcher.stop)

    def answer(self, request):
        path = request.url.path.partition("/api/v1/")[2]
        if request.method == "GET":
            return httpx.Response(200, json=CHOICES[path]) if path in CHOICES else httpx.Response(404, json={})
        self.sent.append((path, json.loads(request.content)))
        return httpx.Response(200, json={"resourceId": 1})

    def call(self, name, /, **arguments):
        bank = skill_client.FineractClient(base_url="https://bank.example/api/v1", username="u", password="p")
        try:
            return get_tool(name).handler(bank, **arguments)
        except TypeError as error:  # it says so, but lists nothing
            return {"ok": False, "error": str(error)}

    def check_choice(self, name, listed, not_listed=(), /, **arguments):
        found = self.call(name, **arguments)
        self.assertEqual((found["ok"], self.sent), (False, []), name)
        for word in listed:
            self.assertIn(word, found["error"], name)
        for word in not_listed:
            self.assertNotIn(word, found["error"], name)

    def test_loans_need_a_product(self):
        products = ("71", "Micro loan", "72", "Harvest loan")
        self.check_choice("create_loan", products, client_id=8, **LOAN)
        self.check_choice("create_group_loan", products, group_id=8, **LOAN)

    def test_a_savings_account_needs_a_product(self):
        self.check_choice("create_savings_account", ("81", "Passbook", "82", "Youth saver"), client_id=8)

    def test_clients_and_groups_need_an_office(self):
        offices = ("31", "Head office", "32", "Oaxaca")
        self.check_choice("create_client", offices, firstname="Ana", lastname="Ruiz")
        self.check_choice("create_group", offices, name="Weavers")

    def test_a_fee_needs_a_charge(self):
        fees = ("41", "Card fee", "42", "Statement fee")
        self.check_choice("apply_savings_charge", fees, ("Old fee", "Late fee"), account_id=8, amount=5)

    def test_closing_needs_a_reason(self):
        self.check_choice("close_client", ("91", "Moved away", "92", "Deceased"), client_id=8)

    def test_no_description_offers_an_id(self):
        offered = []
        for tool in list_tools():
            for schema in (tool.to_mcp_schema()["inputSchema"], tool.to_openai_schema()["function"]["parameters"]):
                for name, one in schema["properties"].items():
                    if name.endswith("_id") and one.get("default") is not None:
                        offered.append((tool.name, name))
        self.assertEqual(offered, [])
        for name, id in (("close_client", "closure_reason_id"), ("create_loan", "product_id")):
            self.assertIn(id, get_tool(name).to_mcp_schema()["inputSchema"]["properties"])

    def test_named_ids_are_used(self):
        for name, key, value, arguments in (
            ("create_loan", "productId", 72, {"client_id": 8, "product_id": 72} | LOAN),
            ("create_group_loan", "productId", 71, {"group_id": 8, "product_id": 71} | LOAN),
            ("create_savings_account", "productId", 1, {"client_id": 8, "product_id": 1}),
            ("create_client", "officeId", 32, {"firstname": "Ana", "lastname": "Ruiz", "office_id": 32}),
            ("create_group", "officeId", 1, {"name": "Weavers", "office_id": 1}),
            ("create_center", "officeId", 32, {"name": "Market", "office_id": 32}),
            ("apply_savings_charge", "chargeId", 42, {"account_id": 8, "amount": 5, "charge_id": 42}),
            ("close_client", "closureReasonId", 91, {"client_id": 8, "closure_reason_id": 91}),
        ):
            self.sent.clear()
            self.assertTrue(self.call(name, **arguments)["ok"], name)
            self.assertEqual([body[key] for _, body in self.sent], [value], name)


if __name__ == "__main__":
    unittest.main()
