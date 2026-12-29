from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from fastmcp.exceptions import ToolError
import httpx

import mcp_server
from core import api_server
from tools.domains import savings
from tools.mcp_adapter import fineract_client

sys.path.insert(0, str(Path("../agent-skill/mifos-agent").resolve()))
from fineract_skill import client as skill_client
from fineract_skill import get_tool

DAY = [2026, 12, 7]
PESOS = {"code": "MXN"}


def deposit(id, amount, undone):
    kind = {"value": "Deposit"}
    return {"id": id, "transactionType": kind, "date": DAY, "amount": amount, "runningBalance": 500.0} | {
        "currency": PESOS, "reversed": undone
    }


def repayment(id, amount, undone):
    kind = {"value": "Repayment"}
    return {"id": id, "type": kind, "date": DAY, "amount": amount, "outstandingLoanBalance": 900.0} | {
        "manuallyReversed": undone
    }


# As Fineract sends them: each kind of account has its own name for the mark.
SAVINGS = [deposit(13, 20000.0, True), deposit(12, 300.0, False), deposit(11, 200.0, False)]
LOAN = [repayment(1, 100.0, False), repayment(2, 250.0, True), repayment(3, 70.0, False)]


class Check(unittest.TestCase):
    def setUp(self):
        self.answer = None
        self.savings, self.loan = SAVINGS, LOAN
        for name in ("execute_get", "execute_post"):
            patcher = patch.object(fineract_client, name, side_effect=self.get)
            patcher.start()
            self.addCleanup(patcher.stop)

    def get(self, endpoint, *_, **__):
        if self.answer:
            return self.answer
        if endpoint.startswith("savingsaccounts/8"):
            return {"id": 8, "currency": PESOS, "transactions": self.savings}
        return {"id": 8, "currency": PESOS, "status": {"value": "Active"}, "transactions": self.loan}

    def ask_server(self, name, **arguments):
        tool = getattr(mcp_server, name)
        try:
            return getattr(tool, "fn", tool)(**arguments)
        except ToolError as error:
            return {"error": str(error)}

    def ask_skill(self, name, **arguments):
        """The skill with its own client, up to the answer of the bank."""

        def reply(request):
            path = str(request.url).partition("/api/v1/")[2]
            found = self.get(path)
            return httpx.Response(503 if "error" in found else 200, json=found)

        real = httpx.Client

        def make(*arguments, **options):
            return real(*arguments, **(options | {"transport": httpx.MockTransport(reply)}))

        with patch.object(skill_client.httpx, "Client", make):
            bank = skill_client.FineractClient(
                base_url="https://bank.example/fineract-provider/api/v1", username="u", password="p"
            )
            return get_tool(name).handler(bank, **arguments)

    def get_ids(self, transactions, key="transactionId"):
        return [one[key] for one in transactions]

    def test_the_savings_history_of_the_server(self):
        self.assertEqual(self.get_ids(self.ask_server("get_savings_txns", accountId=8)["transactions"]), [12, 11])
        reply = TestClient(api_server.app).get("/api/savings/8/transactions")
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(self.get_ids(reply.json(), "id"), [12, 11])
        self.assertEqual(self.get_ids(savings.get_savings_transactions.func(8), "id"), [12, 11])

    def test_the_savings_history_of_the_skill(self):
        found = self.ask_skill("get_savings_transactions", account_id=8)
        self.assertEqual(self.get_ids(found["data"]["transactions"]), [12, 11])

    def test_the_loan_history_of_the_skill(self):
        found = self.ask_skill("get_loan_transactions", loan_id=8)
        self.assertEqual(self.get_ids(found["data"]["transactions"]), [1, 3])

    def test_the_loan_history_of_the_server(self):
        self.assertEqual(self.get_ids(self.ask_server("get_loan_hist", loanId=8)["transactions"]), [1, 3])

    def test_other_transactions_stay(self):
        found = self.ask_server("get_savings_txns", accountId=8)
        self.assertEqual(found["currency"], "MXN")
        self.savings = [{k: v for k, v in one.items() if k != "reversed"} for one in SAVINGS]
        self.loan = [{k: v for k, v in one.items() if k != "manuallyReversed"} for one in LOAN]
        histories = [
            self.ask_server("get_savings_txns", accountId=8)["transactions"],
            self.ask_skill("get_savings_transactions", account_id=8)["data"]["transactions"],
        ]
        for history in histories:
            self.assertEqual([(one["transactionId"], one["amount"]) for one in history], [(13, 20000), (12, 300), (11, 200)])
        loan = self.ask_skill("get_loan_transactions", loan_id=8)["data"]["transactions"]
        self.assertEqual([(one["transactionId"], one["type"]) for one in loan], [(n, "Repayment") for n in (1, 2, 3)])

    def test_errors_are_still_reported(self):
        self.answer = {"error": "maintenance", "developerMessage": "maintenance"}
        self.assertIn("maintenance", self.ask_server("get_savings_txns", accountId=8)["error"])
        self.assertFalse(self.ask_skill("get_savings_transactions", account_id=8)["ok"])
        self.assertFalse(self.ask_skill("get_loan_transactions", loan_id=8)["ok"])


if __name__ == "__main__":
    unittest.main()
