import unittest
from unittest.mock import patch

import mcp_server
from tools.mcp_adapter import fineract_client


class Check(unittest.TestCase):
    def withdraw(self, amount, available, **overdraft):
        """Returns the refusal, or None if the money was paid out."""
        account = {"id": 7, "status": {"value": "Active"}, **overdraft}
        account["summary"] = {"accountBalance": available, "availableBalance": available}
        tool = getattr(mcp_server.withdraw, "fn", mcp_server.withdraw)
        with (
            patch.object(fineract_client, "execute_get", return_value=account),
            patch.object(fineract_client, "execute_post", return_value={"resourceId": 6}) as post,
        ):
            try:
                result = tool(accountId=7, amount=amount, paymentTypeId=4)
            except Exception as error:
                result = {"error": str(error)}
        self.assertEqual("error" in result, not post.called)
        return result.get("error")

    def test_the_overdraft_can_be_used_down_to_its_limit(self):
        for amount, available in ((400, 100), (600, 100), (300, -200)):
            with self.subTest(amount=amount, available=available):
                self.assertIsNone(self.withdraw(amount, available, allowOverdraft=True, overdraftLimit=500))

    def test_not_beyond_its_limit(self):
        for amount, available in ((601, 100), (301, -200)):
            with self.subTest(amount=amount, available=available):
                self.assertTrue(self.withdraw(amount, available, allowOverdraft=True, overdraftLimit=500))

    def test_the_refusal_names_the_limit(self):
        self.assertIn("500", self.withdraw(701, 100, allowOverdraft=True, overdraftLimit=500))

    def test_without_an_overdraft_only_the_balance_counts(self):
        for account in ({}, {"allowOverdraft": False}, {"allowOverdraft": False, "overdraftLimit": 500}):
            with self.subTest(account):
                self.assertTrue(self.withdraw(150, 100, **account))
                self.assertIsNone(self.withdraw(100, 100, **account))


if __name__ == "__main__":
    unittest.main()
