import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path("mifos-agent").resolve()))
from fineract_skill import client as skill_client
from fineract_skill import get_tool

TYPES = [{"id": 21, "name": "Cash desk"}, {"id": 22, "name": "Bank transfer"}]
SAVINGS = {"deposit": {"account_id": 8, "amount": 50}, "withdraw": {"account_id": 8, "amount": 50}}
ALL = SAVINGS | {"make_repayment": {"loan_id": 8, "amount": 50}}


class Check(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.types = httpx.Response(200, json=TYPES)
        real = httpx.Client

        def make(*arguments, **options):
            return real(*arguments, **(options | {"transport": httpx.MockTransport(self.answer)}))

        patcher = patch.object(skill_client.httpx, "Client", make)
        patcher.start()
        self.addCleanup(patcher.stop)

    def answer(self, request):
        if request.method == "GET":
            return self.types if request.url.path.endswith("/paymenttypes") else httpx.Response(404, json={})
        self.sent.append(json.loads(request.content))
        return httpx.Response(200, json={"resourceId": 1})

    def call(self, name, **more):
        self.sent.clear()
        bank = skill_client.FineractClient(base_url="https://bank.example/api/v1", username="u", password="p")
        return get_tool(name).handler(bank, **(ALL[name] | more))

    def check_refused(self, name, **more):
        found = self.call(name, **more)
        self.assertEqual((found["ok"], self.sent), (False, []), (name, more))
        return found["error"]

    def test_the_payment_type_is_sent(self):
        for name in ALL:
            self.assertTrue(self.call(name, payment_type_id=22)["ok"], name)
            [body] = self.sent
            self.assertEqual((body["paymentTypeId"], body["transactionAmount"]), (22, 50), name)
            self.assertNotIn("receiptNumber", body)

    def test_savings_list_the_choices(self):
        for name in SAVINGS:
            for more in ({}, {"receipt_number": "R-7"}):
                error = self.check_refused(name, **more)
                for word in ("21", "Cash desk", "22", "Bank transfer"):
                    self.assertIn(word, error, name)

    def test_choices_that_cannot_be_loaded(self):
        self.types = httpx.Response(503, json={"developerMessage": "Maintenance until noon"})
        for name in SAVINGS:
            self.assertIn("Maintenance until noon", self.check_refused(name))

    def test_a_repayment_needs_no_payment_type(self):
        self.assertTrue(self.call("make_repayment")["ok"])
        [body] = self.sent
        self.assertFalse({"paymentTypeId", "receiptNumber"} & set(body))
        self.assertEqual(body["transactionAmount"], 50)

    def test_the_receipt_number(self):
        for name in ALL:
            self.assertTrue(self.call(name, payment_type_id=21, receipt_number="R-7")["ok"], name)
            self.assertEqual((self.sent[0]["receiptNumber"], self.sent[0]["paymentTypeId"]), ("R-7", 21))
            for blank in ("", "   "):
                self.assertTrue(self.call(name, payment_type_id=21, receipt_number=blank)["ok"], name)
                self.assertNotIn("receiptNumber", self.sent[0])
        self.check_refused("make_repayment", receipt_number="R-7")
        self.assertTrue(self.call("make_repayment", receipt_number="  ")["ok"])
        self.assertNotIn("receiptNumber", self.sent[0])

    def test_ids_that_cannot_exist(self):
        for name in ALL:
            for wrong in (0, -3):
                self.check_refused(name, payment_type_id=wrong)

    def test_the_assistant_sees_the_arguments(self):
        for name in ALL:
            tool = get_tool(name)
            for schema in (tool.to_mcp_schema()["inputSchema"], tool.to_openai_schema()["function"]["parameters"]):
                for argument, kind in (("payment_type_id", "integer"), ("receipt_number", "string")):
                    self.assertEqual(schema["properties"][argument]["type"], kind, name)
                    self.assertNotIn(argument, schema["required"], name)


if __name__ == "__main__":
    unittest.main()
