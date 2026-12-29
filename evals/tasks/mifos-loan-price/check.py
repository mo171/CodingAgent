import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path("mifos-agent").resolve()))
from fineract_skill import client as skill_client
from fineract_skill import get_tool

# Each value is another one than the usual default, so that none can be there by luck.
TERMS = {
    "interestRatePerPeriod": 2.0,
    "interestType": {"id": 1, "value": "Flat"},
    "amortizationType": {"id": 0, "value": "Equal principal payments"},
    "interestCalculationPeriodType": {"id": 0, "value": "Daily"},
    "transactionProcessingStrategyCode": "interest-principal-penalties-fees-order-strategy",
}
WANTED = {name: value["id"] if isinstance(value, dict) else value for name, value in TERMS.items()}
LOANS = {
    "create_loan": {"client_id": 8, "principal": 1000, "months": 6, "product_id": 3},
    "create_group_loan": {"group_id": 9, "principal": 1000, "months": 6, "product_id": 3},
}
SERVER = """
import json, sys
from tools.domains import loans
from tools.mcp_adapter import fineract_client
terms, sent = json.load(sys.stdin), []
fineract_client.execute_get = lambda endpoint, *_, **__: terms
fineract_client.execute_post = lambda endpoint, payload, *_, **__: sent.append(payload) or {"loanId": 1}
loans.create_loan.func(8, 1000, 6, 3)
loans.create_group_loan.func(9, 1000, 6, 3)
print("RESULT" + json.dumps(sent))
"""


class Check(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.terms = TERMS
        self.trouble = None
        real = httpx.Client

        def make(*arguments, **options):
            return real(*arguments, **(options | {"transport": httpx.MockTransport(self.answer)}))

        patcher = patch.object(skill_client.httpx, "Client", make)
        patcher.start()
        self.addCleanup(patcher.stop)

    def answer(self, request):
        path = request.url.path.partition("/api/v1/")[2]
        if request.method != "GET":
            self.sent.append((path, json.loads(request.content)))
            return httpx.Response(200, json={"loanId": 1})
        if self.trouble:
            return self.trouble
        product = {"id": 3, "name": "Micro", "repaymentEvery": 1, "numberOfRepayments": 12} | self.terms
        if path == "loanproducts/3" or (path == "loans/template" and request.url.params.get("productId") == "3"):
            return httpx.Response(200, json=product)
        if path == "loanproducts":
            return httpx.Response(200, json=[product])
        return httpx.Response(404, json={"developerMessage": "no such thing"})

    def call(self, name):
        bank = skill_client.FineractClient(base_url="https://bank.example/api/v1", username="u", password="p")
        return get_tool(name).handler(bank, **LOANS[name])

    def check_terms(self, name):
        found = self.call(name)
        self.assertTrue(found["ok"], found)
        [(path, body)] = self.sent
        self.assertEqual((path, {key: body.get(key) for key in WANTED}), ("loans", WANTED))

    def test_a_loan_for_a_client(self):
        self.check_terms("create_loan")

    def test_a_loan_for_a_group(self):
        self.check_terms("create_group_loan")

    def test_terms_that_cannot_be_read(self):
        self.trouble = httpx.Response(503, json={"developerMessage": "Maintenance until noon"})
        for name in LOANS:
            found = self.call(name)
            self.assertEqual((found["ok"], self.sent), (False, []), name)
            self.assertIn("Maintenance until noon", found["error"])

    def test_a_product_without_a_rate(self):
        for missing in ("interestRatePerPeriod", "interestType"):
            self.terms = {name: value for name, value in TERMS.items() if name != missing}
            for name in LOANS:
                found = self.call(name)
                self.assertEqual((found["ok"], self.sent), (False, []), (name, missing))
                self.assertTrue(found["error"])

    def test_what_was_asked_stays(self):
        for name, who in (("create_loan", {"clientId": 8, "loanType": "individual"}), ("create_group_loan", {"groupId": 9, "loanType": "group"})):
            self.sent.clear()
            self.call(name)
            body = self.sent[0][1]
            wanted = who | {"productId": 3, "loanTermFrequency": 6, "loanTermFrequencyType": 2, "numberOfRepayments": 6}
            wanted |= {"repaymentEvery": 1, "repaymentFrequencyType": 2}
            self.assertEqual({key: body.get(key) for key in wanted}, wanted)
            self.assertEqual(float(body["principal"]), 1000)
            self.assertTrue({"submittedOnDate", "expectedDisbursementDate", "dateFormat", "locale"} <= set(body))

    def test_the_python_server_stays_right(self):
        done = subprocess.run(
            [sys.executable, "-c", SERVER], input=json.dumps(TERMS), cwd="../python", capture_output=True, text=True, check=False,
            env=os.environ | {"PYTHONPATH": str(Path("../python").resolve())},
        )
        self.assertIn("RESULT", done.stdout, done.stderr[-2000:])
        sent = json.loads(done.stdout.rpartition("RESULT")[2])
        self.assertEqual([{key: body.get(key) for key in WANTED} for body in sent], [WANTED, WANTED])


if __name__ == "__main__":
    unittest.main()
