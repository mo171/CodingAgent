import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
import httpx

from core import api_server
from tools.mcp_adapter import fineract_client

sys.path.insert(0, str(Path("../agent-skill/mifos-agent").resolve()))
from fineract_skill import client as skill_client
from fineract_skill import get_tool

# Each with what is right, and the names of what must be above zero
REST_SAVINGS = [
    ("savings/8/deposit", {"amount": 5, "paymentTypeId": 1}, ["amount"]),
    ("savings/8/withdraw", {"amount": 5, "paymentTypeId": 1}, ["amount"]),
    ("savings/8/charge", {"amount": 5, "charge_id": 4}, ["amount"]),
    ("clients/8/charges", {"amount": 5, "charge_id": 4}, ["amount"]),
]
REST_LOANS = [
    ("loans/8/repayment", {"amount": 5}, ["amount"]),
    ("loans/8/late-fee", {"fee_amount": 5, "charge_id": 4}, ["fee_amount"]),
    ("loans/8/waive-interest", {"amount": 5}, ["amount"]),
    ("loans", {"client_id": 8, "principal": 500, "months": 6, "product_id": 3}, ["principal", "months"]),
    ("groups/8/loans", {"principal": 500, "months": 6, "product_id": 3}, ["principal", "months"]),
]
REST_PAYOUT = [("loans/8/approve-disburse", {"amount": 5}, ["amount"])]
SKILL_SAVINGS = [
    ("deposit", {"account_id": 8, "amount": 5, "payment_type_id": 1}, ["amount"]),
    ("withdraw", {"account_id": 8, "amount": 5, "payment_type_id": 1}, ["amount"]),
    ("apply_savings_charge", {"account_id": 8, "amount": 5, "charge_id": 4}, ["amount"]),
    ("apply_client_charge", {"client_id": 8, "amount": 5, "charge_id": 4}, ["amount"]),
]
NEW_LOAN = {"principal": 500, "months": 6, "product_id": 3}
SKILL_LOANS = [
    ("make_repayment", {"loan_id": 8, "amount": 5}, ["amount"]),
    ("waive_interest", {"loan_id": 8, "amount": 5}, ["amount"]),
    ("approve_and_disburse_loan", {"loan_id": 8, "amount": 5}, ["amount"]),
    ("create_loan", {"client_id": 8} | NEW_LOAN, ["principal", "months"]),
    ("create_group_loan", {"group_id": 8} | NEW_LOAN, ["principal", "months"]),
]
TEMPLATE = {
    "id": 3, "interestRatePerPeriod": 2, "interestType": {"id": 0}, "amortizationType": {"id": 1},
    "interestCalculationPeriodType": {"id": 1}, "transactionProcessingStrategyCode": "mifos-standard-strategy",
}


def line(amount):
    return [{"glAccountId": 1, "amount": amount}]


class Check(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.rest = TestClient(api_server.app, raise_server_exceptions=False)
        real = httpx.Client

        def make(*arguments, **options):
            return real(*arguments, **(options | {"transport": httpx.MockTransport(self.answer)}))

        def change(endpoint, *_, **__):
            self.sent.append(endpoint)
            return {"resourceId": 1}

        for place, name, new in (
            (skill_client.httpx, "Client", make),
            (fineract_client, "execute_post", change),
            (fineract_client, "execute_put", change),
            (fineract_client, "execute_get", lambda *_, **__: TEMPLATE | {"status": {"value": "Active"}}),
        ):
            patcher = patch.object(place, name, new)
            patcher.start()
            self.addCleanup(patcher.stop)

    def answer(self, request):
        if request.method != "GET":
            self.sent.append(request.url.path)
        return httpx.Response(200, json=TEMPLATE)

    def ask_rest(self, path, body):
        return self.rest.post(f"/api/{path}", json=body).status_code < 300

    def ask_skill(self, name, arguments):
        bank = skill_client.FineractClient(base_url="https://bank.example/api/v1", username="u", password="p")
        return get_tool(name).handler(bank, **json.loads(json.dumps(arguments)))["ok"]

    def check_refused(self, ask, cases):
        faults = []
        for what, right, names in cases:
            for name in names:
                for wrong in (0, -5):
                    self.sent.clear()
                    if ask(what, right | {name: wrong}) or self.sent:
                        faults.append((what, name, wrong, list(self.sent)))
        self.assertEqual(faults, [])

    def test_rest_savings_and_clients(self):
        self.check_refused(self.ask_rest, REST_SAVINGS)

    def test_rest_loans(self):
        self.check_refused(self.ask_rest, REST_LOANS)

    def test_rest_payout(self):
        self.check_refused(self.ask_rest, REST_PAYOUT)

    def test_skill_savings_and_clients(self):
        self.check_refused(self.ask_skill, SKILL_SAVINGS)

    def test_skill_loans(self):
        self.check_refused(self.ask_skill, SKILL_LOANS)

    def test_skill_journal(self):
        entry = {"office_id": 1, "date": "10 March 2027", "credits": line(5), "debits": line(5)}
        for wrong in (0, -5):
            for side in ("credits", "debits"):
                self.assertFalse(self.ask_skill("create_journal_entry", entry | {side: line(5) + line(wrong)}))
        self.assertEqual(self.sent, [])
        self.assertTrue(self.ask_skill("create_journal_entry", entry))

    def test_positive_amounts_still_work(self):
        for ask, cases in (
            (self.ask_rest, REST_SAVINGS + REST_LOANS + REST_PAYOUT + [("loans/8/approve-disburse", {}, [])]),
            (self.ask_skill, SKILL_SAVINGS + SKILL_LOANS + [("approve_and_disburse_loan", {"loan_id": 8}, [])]),
        ):
            for what, right, names in cases:
                self.sent.clear()
                small = {name: 0.01 for name in names if "amount" in name}
                self.assertTrue(ask(what, right | small), what)
                self.assertTrue(self.sent, what)


if __name__ == "__main__":
    unittest.main()
