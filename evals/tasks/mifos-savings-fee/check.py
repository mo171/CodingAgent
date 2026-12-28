import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import mcp_server
from core import api_server
from tools.mcp_adapter import fineract_client


def charge(id, name, amount, to, time="Specified due date", active=True):
    kinds = {"chargeAppliesTo": {"value": to}, "chargeTimeType": {"value": time}}
    return {"id": id, "name": name, "amount": amount, "active": active, **kinds}


CHARGES = [
    charge(1, "Withdrawal fee", 2, "Savings", "Withdrawal Fee"),
    charge(41, "Maintenance fee", 15, "Savings"),
    charge(6, "Old upkeep fee", 10, "Savings", active=False),
    charge(7, "Late payment fee", 5, "Loan"),
]


ACTIVE = {"id": 8, "status": {"value": "Active", "active": True}}


def get(endpoint, *_, **__):
    """What Fineract answers, whichever function asks."""
    if endpoint.startswith("charges"):
        return CHARGES
    return ACTIVE if endpoint.startswith(("loans/8", "savingsaccounts/8")) else {"error": "HTTP 404"}


class Check(unittest.TestCase):
    def setUp(self):
        for name, behaviour in (("execute_get", {"side_effect": get}), ("execute_post", {"return_value": {"resourceId": 3}})):
            patcher = patch.object(fineract_client, name, **behaviour)
            self.post = patcher.start()  # the last one
            self.addCleanup(patcher.stop)

    def call(self, tool, **arguments):
        try:
            return getattr(tool, "fn", tool)(**arguments)
        except Exception as error:
            return {"error": str(error)}

    def test_the_chosen_charge_is_applied(self):
        result = self.call(mcp_server.apply_savings_fee, accountId=8, amount=15, chargeId=41)
        self.assertNotIn("error", result)
        endpoint, sent = self.post.call_args.args
        self.assertEqual(endpoint, "savingsaccounts/8/charges")
        self.assertEqual((sent["chargeId"], sent["amount"]), (41, 15))

    def test_nothing_is_charged_without_a_choice(self):
        result = self.call(mcp_server.apply_savings_fee, accountId=8, amount=15)
        self.post.assert_not_called()
        self.assertTrue(result.get("error"))

    def test_the_error_lists_the_charges_that_fit(self):
        error = self.call(mcp_server.apply_savings_fee, accountId=8, amount=15).get("error", "")
        self.assertIn("Maintenance fee", error)
        self.assertIn("41", error)
        for other in ("Withdrawal fee", "Old upkeep fee", "Late payment fee"):
            self.assertNotIn(other, error)

    def test_loans_still_offer_loan_charges(self):
        result = self.call(mcp_server.apply_loan_fee, loanId=8, feeAmount=5)
        self.post.assert_not_called()
        self.assertIn("Late payment fee", result["error"])
        self.assertNotIn("Maintenance fee", result["error"])

    def ask_rest(self, path, body, target):
        client = TestClient(api_server.app)
        self.assertIn(client.post(path, json=body).status_code, range(400, 500))
        self.post.assert_not_called()
        self.assertEqual(client.post(path, json=body | {"charge_id": 5}).status_code, 200)
        endpoint, sent = self.post.call_args.args
        self.assertEqual((endpoint, sent["chargeId"]), (target, 5))

    def test_the_rest_api_needs_a_charge_for_savings(self):
        self.ask_rest("/api/savings/8/charge", {"amount": 15}, "savingsaccounts/8/charges")

    def test_the_rest_api_needs_a_charge_for_loans(self):
        self.ask_rest("/api/loans/8/late-fee", {"fee_amount": 15}, "loans/8/charges")


if __name__ == "__main__":
    unittest.main()
