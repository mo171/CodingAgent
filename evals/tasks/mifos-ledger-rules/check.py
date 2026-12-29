import asyncio
import os
import unittest
from unittest.mock import patch

os.environ["MCP_AGENT_PROFILE"] = "all"  # by default, the server shows only tools that read

from fastapi.testclient import TestClient
from fastmcp import Client

import mcp_server
from core import api_server
from tools.mcp_adapter import fineract_client


def lines(*amounts, account=7):
    return [{"glAccountId": account, "amount": amount} for amount in amounts]


ENTRY = {"office": 2, "currency": "MXN", "credits": lines(100, account=5), "debits": lines(60, 40)}


class Check(unittest.TestCase):
    def setUp(self):
        self.sent = []

        def post(endpoint, payload, *_, **__):
            self.sent.append((endpoint, payload))
            return {"transactionId": "abc"}

        patcher = patch.object(fineract_client, "execute_post", side_effect=post)
        patcher.start()
        self.addCleanup(patcher.stop)

    def record(self, way, **changes):
        """Whether it was accepted, by the way that a client of the server takes."""
        entry = {key: value for key, value in (ENTRY | changes).items() if value is not None}
        names = {"mcp": ("officeId", "currencyCode"), "rest": ("office_id", "currency_code")}[way]
        for old, new in zip(("office", "currency"), names, strict=True):
            if old in entry:
                entry[new] = entry.pop(old)
        entry |= {"date": "10 March 2027", "comment": "Rent"}
        if way == "rest":
            api = TestClient(api_server.app, raise_server_exceptions=False)
            return api.post("/api/accounting/journal-entries", json=entry).status_code == 200

        async def call():
            async with Client(mcp_server.mcp) as client:
                return await client.call_tool("record_journal_entry", entry, raise_on_error=False)

        return not asyncio.run(call()).is_error

    def check_refused(self, *cases):
        for way in ("mcp", "rest"):
            for changes in cases:
                accepted = self.record(way, **changes)
                self.assertEqual((accepted, self.sent), (False, []), f"{way}: {changes}")

    def test_a_correct_entry_is_sent(self):
        for way in ("mcp", "rest"):
            self.sent.clear()
            self.assertTrue(self.record(way, currency=" MXN "), way)
            [(endpoint, payload)] = self.sent
            self.assertEqual((endpoint, payload["currencyCode"], payload["officeId"]), ("journalentries", "MXN", 2))
            for side in ("credits", "debits"):
                self.assertEqual([(one["glAccountId"], one["amount"]) for one in payload[side]],
                                 [(one["glAccountId"], one["amount"]) for one in ENTRY[side]])
            self.assertEqual((payload["comments"], payload["transactionDate"]), ("Rent", "10 March 2027"))

    def test_the_currency_must_be_given(self):
        self.check_refused({"currency": None}, {"currency": ""}, {"currency": "   "})

    def test_both_sides_need_a_line(self):
        self.check_refused({"credits": []}, {"debits": []}, {"credits": [], "debits": []})

    def test_office_and_accounts(self):
        self.check_refused(*({"office": wrong} for wrong in (0, -1, True)))
        for wrong in (0, -1, True):
            self.check_refused({"credits": lines(100, account=wrong)}, {"debits": lines(100, account=wrong)})

    def test_amounts(self):
        self.check_refused(
            {"debits": lines(100, 0)}, {"credits": lines(100, 0)},
            {"debits": lines(150, -50)}, {"credits": lines(150, -50)},
            {"debits": lines(-100), "credits": lines(-100)},
            {"debits": lines(99, True)}, {"credits": lines(99, True)},
        )

    def test_sides_that_differ(self):
        self.check_refused({"credits": lines(100.01)}, {"debits": lines(60, 39.99)}, {"debits": lines(100, 100)})

    def test_sums_are_exact(self):
        for way in ("mcp", "rest"):
            for credits, debits in ((lines(0.1, 0.2), lines(0.3)), (lines(0.7), lines(*[0.1] * 7)),
                                    (lines(1000000000.01), lines(1000000000, 0.01))):
                self.sent.clear()
                self.assertTrue(self.record(way, credits=credits, debits=debits), (way, credits))
                self.assertEqual(len(self.sent), 1)


if __name__ == "__main__":
    unittest.main()
