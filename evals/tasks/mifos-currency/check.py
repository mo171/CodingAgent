import unittest
from unittest.mock import patch

import mcp_server
from tools.mcp_adapter import fineract_client

PESO = {"code": "MXN", "name": "Mexican Peso", "decimalPlaces": 2}
ACTIVE = {"value": "Active"}


def get_keys(value):
    if isinstance(value, dict):
        return set(value) | {k for v in value.values() for k in get_keys(v)}
    if isinstance(value, list):
        return {k for v in value for k in get_keys(v)}
    return set()


class Check(unittest.TestCase):
    def call(self, tool, response, **arguments):
        with patch.object(fineract_client, "execute_get", return_value=response):
            result = getattr(tool, "fn", tool)(**arguments)
        self.assertEqual([k for k in get_keys(result) if "USD" in k], [])
        return result

    def assert_mxn(self, result, shown):
        """Once for the whole list or in each entry: both are next to the amounts."""
        self.assertIn("MXN", (result.get("currency"), shown.get("currency")))

    def test_accounts_of_a_client(self):
        loan = {"id": 1, "accountNo": "01", "status": ACTIVE, "loanBalance": 200.0, "currency": PESO}
        savings = {"id": 2, "accountNo": "02", "status": ACTIVE, "accountBalance": 5.0, "currency": {"code": "KES"}}
        result = self.call(
            mcp_server.get_client_accts, {"loanAccounts": [loan], "savingsAccounts": [savings]}, clientId=5
        )
        [loan], [savings] = result["loanAccounts"], result["savingsAccounts"]
        self.assertEqual((loan["outstandingBalance"], loan["currency"]), (200.0, "MXN"))
        self.assertEqual((savings["outstandingBalance"], savings["currency"]), (5.0, "KES"))

    def test_loan(self):
        response = {"id": 9, "status": ACTIVE, "approvedPrincipal": 20.0, "currency": PESO}
        response["summary"] = {"totalOutstanding": 18.0}
        loan = self.call(mcp_server.get_loan, response, loanId=9)["data"]
        self.assertEqual((loan["principal"], loan["outstandingBalance"], loan["currency"]), (20.0, 18.0, "MXN"))

    def test_repayment_schedule(self):
        period = {"period": 1, "dueDate": [2026, 2, 1], "principalDue": 16.0, "interestDue": 2.0}
        period |= {"feeChargesDue": 0.5, "totalDueForPeriod": 18.5, "totalPaidForPeriod": 1.0}
        schedule = {"currency": PESO, "periods": [{"dueDate": [2026, 1, 1]}, period]}
        result = self.call(mcp_server.get_repayment_sched, {"repaymentSchedule": schedule}, loanId=9)
        [shown] = result["periods"]
        self.assert_mxn(result, shown)
        names = ("principalDue", "interestDue", "feesDue", "totalDue", "totalPaid")
        self.assertEqual([shown[name] for name in names], [16.0, 2.0, 0.5, 18.5, 1.0])

    def test_loan_history(self):
        paid = {"id": 3, "type": {"value": "Repayment"}, "date": [2026, 2, 1], "amount": 18.0}
        paid["outstandingLoanBalance"] = 182.0
        response = {"accountNo": "01", "status": ACTIVE, "currency": PESO, "transactions": [paid]}
        result = self.call(mcp_server.get_loan_hist, response, loanId=9)
        [shown] = result["transactions"]
        self.assert_mxn(result, shown)
        self.assertEqual((shown["amount"], shown["runningBalance"]), (18.0, 182.0))

    def test_savings(self):
        response = {"id": 2, "status": ACTIVE, "currency": PESO}
        response["summary"] = {"accountBalance": 50.0, "availableBalance": 45.0}
        result = self.call(mcp_server.get_savings, response, accountId=2)
        self.assertEqual((result["balance"], result["availableBalance"], result["currency"]), (50.0, 45.0, "MXN"))

    def test_savings_transactions(self):
        paid = {"id": 4, "transactionType": {"value": "Deposit"}, "date": [2026, 2, 1], "currency": PESO}
        paid |= {"amount": 5.0, "runningBalance": 7.0}
        result = self.call(mcp_server.get_savings_txns, {"transactions": [paid]}, accountId=2)
        [shown] = result["transactions"]
        self.assert_mxn(result, shown)
        self.assertEqual((shown["amount"], shown["runningBalance"]), (5.0, 7.0))

    def test_null_if_fineract_does_not_say(self):
        """Without it, or with an empty one: in each tool the answer is null, and not left out."""
        for currency in ({}, {"currency": None}, {"currency": {}}):
            account = {"id": 1, "accountNo": "01", "status": ACTIVE, **currency}
            period = {"period": 1, "dueDate": [2026, 2, 1], "principalDue": 16.0}
            paid = {"id": 3, "type": {"value": "Repayment"}, "date": [2026, 2, 1], "amount": 18.0}
            saved = {"id": 4, "transactionType": {"value": "Deposit"}, "date": [2026, 2, 1], "amount": 5.0}
            accounts = {"loanAccounts": [account], "savingsAccounts": [account]}
            result = self.call(mcp_server.get_client_accts, accounts, clientId=5)
            shown = [[result["loanAccounts"][0]], [result["savingsAccounts"][0]]]
            shown.append([self.call(mcp_server.get_loan, account, loanId=9)["data"]])
            shown.append([self.call(mcp_server.get_savings, account, accountId=2)])
            schedule = {"repaymentSchedule": {**currency, "periods": [period]}}
            result = self.call(mcp_server.get_repayment_sched, schedule, loanId=9)
            shown.append([result, result["periods"][0]])
            result = self.call(mcp_server.get_loan_hist, {**account, "transactions": [paid]}, loanId=9)
            shown.append([result, result["transactions"][0]])
            result = self.call(mcp_server.get_savings_txns, {"transactions": [{**saved, **currency}]}, accountId=2)
            shown.append([result, result["transactions"][0]])
            for places in shown:
                found = [place["currency"] for place in places if "currency" in place]
                self.assertEqual(set(found), {None}, places)


if __name__ == "__main__":
    unittest.main()
