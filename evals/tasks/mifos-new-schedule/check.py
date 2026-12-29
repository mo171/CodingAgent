import asyncio
import unittest
from unittest.mock import patch

from fastmcp import Client

import mcp_server
from tools.mcp_adapter import fineract_client

REASONS = [
    {"id": 61, "name": "Lost harvest", "active": True},
    {"id": 62, "name": "Illness", "active": True},
    {"id": 63, "name": "Old reason", "active": False},
]
RIGHT = {"rescheduleReasonId": 62, "extraTerms": 2}


class Check(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.status = "Active"
        self.template = {"rescheduleReasons": REASONS}
        for name, behaviour in (("execute_get", self.get), ("execute_post", self.post)):
            patcher = patch.object(fineract_client, name, side_effect=behaviour)
            patcher.start()
            self.addCleanup(patcher.stop)

    def get(self, endpoint, *_, **__):
        if endpoint.startswith("rescheduleloans/template"):
            return self.template
        return {"id": 8, "status": {"value": self.status}}

    def post(self, endpoint, payload, *_, **__):
        self.sent.append((endpoint, payload))
        return {"resourceId": 5}

    def ask(self, **arguments):
        """The error, or None if the request was accepted."""

        async def call():
            async with Client(mcp_server.mcp) as client:
                whole = {"loanId": 8, "rescheduleFromDate": "15 March 2027"} | arguments
                return await client.call_tool("reschedule_loan_app", whole, raise_on_error=False)

        self.sent.clear()
        found = asyncio.run(call())
        return found.content[0].text if found.is_error else None

    def check_refused(self, **arguments):
        error = self.ask(**arguments)
        self.assertTrue(error, arguments)
        self.assertEqual(self.sent, [], arguments)
        return error

    def check_list(self, error):
        for word in ("61", "Lost harvest", "62", "Illness"):
            self.assertIn(word, error)
        self.assertNotIn("Old reason", error)

    def test_the_reason_is_sent(self):
        self.assertIsNone(self.ask(**RIGHT, adjustedDueDate="20 March 2027", graceOnPrincipal=1, newInterestRate=1.5))
        [(endpoint, payload)] = self.sent
        self.assertEqual((endpoint, payload["rescheduleReasonId"]), ("rescheduleloans", 62))
        changes = {"adjustedDueDate": "20 March 2027", "graceOnPrincipal": 1, "newInterestRate": 1.5, "extraTerms": 2}
        self.assertEqual({name: payload.get(name) for name in changes}, changes)

    def test_a_missing_reason_lists_the_active_ones(self):
        self.check_list(self.check_refused(extraTerms=2))

    def test_a_reason_that_is_not_active_is_refused(self):
        for wrong in (63, 64):
            self.check_list(self.check_refused(extraTerms=2, rescheduleReasonId=wrong))

    def test_reasons_that_cannot_be_offered(self):
        self.template = {"error": "Fineract Error: maintenance until noon", "status_code": 503}
        self.assertIn("maintenance until noon", self.check_refused(extraTerms=2))
        for nothing in ([], [REASONS[2]]):
            self.template = {"rescheduleReasons": nothing}
            error = self.check_refused(extraTerms=2)
            self.assertNotIn("Old reason", error)
            self.assertNotIn("Internal tool", error)

    def test_at_least_one_change(self):
        self.check_refused(rescheduleReasonId=62)
        self.assertIsNone(self.ask(rescheduleReasonId=62, newInterestRate=0))
        self.assertEqual(self.sent[0][1]["newInterestRate"], 0)

    def test_numbers_that_make_no_sense(self):
        for name in ("extraTerms", "graceOnPrincipal"):
            for wrong in (0, -1):
                self.check_refused(rescheduleReasonId=62, newInterestRate=2, **{name: wrong})
        self.check_refused(rescheduleReasonId=62, extraTerms=2, newInterestRate=-1)

    def test_the_rest_stays(self):
        self.assertIsNone(self.ask(**RIGHT, reason="Flood in May"))
        payload = self.sent[0][1]
        wanted = {"loanId": 8, "rescheduleFromDate": "15 March 2027", "rescheduleReasonComment": "Flood in May"}
        self.assertEqual({name: payload[name] for name in wanted}, wanted)
        self.assertTrue({"submittedOnDate", "dateFormat", "locale"} <= set(payload))
        self.assertFalse({"adjustedDueDate", "graceOnPrincipal", "newInterestRate"} & set(payload))
        self.status = "Closed (obligations met)"
        self.assertIn("active", self.check_refused(**RIGHT).lower())


if __name__ == "__main__":
    unittest.main()
