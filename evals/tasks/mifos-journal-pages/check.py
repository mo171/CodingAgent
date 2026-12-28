import asyncio
import unittest
from unittest.mock import patch
from urllib.parse import parse_qsl, urlsplit

from fastmcp import Client

import mcp_server
from tools.mcp_adapter import fineract_client

PAGE = {"totalFilteredRecords": 125, "pageItems": [{"id": 51}]}


class Check(unittest.TestCase):
    def ask(self, **arguments):
        """Returns the answer and what was asked of Fineract, however it was written."""
        asked = []

        def get(endpoint, params=None, **_):
            url = urlsplit(endpoint)
            sent = dict(parse_qsl(url.query)) | {k: str(v) for k, v in (params or {}).items() if v is not None}
            asked.append((url.path, sent))
            return PAGE

        async def call():
            async with Client(mcp_server.mcp) as client:
                return await client.call_tool("list_journal_entries", arguments, raise_on_error=False)

        with patch.object(fineract_client, "execute_get", side_effect=get):
            return asyncio.run(call()), asked

    def test_offset_and_limit_are_passed_on(self):
        result, asked = self.ask(glAccountId=5, transactionId="MAN1", offset=50, limit=25)
        self.assertFalse(result.is_error, result)
        expected = {"glAccountId": "5", "transactionId": "MAN1", "offset": "50", "limit": "25"}
        self.assertEqual(asked, [("journalentries", expected)])

    def test_an_offset_of_0_is_sent(self):
        _, asked = self.ask(offset=0, limit=50)
        self.assertEqual(asked, [("journalentries", {"offset": "0", "limit": "50"})])

    def test_each_of_them_is_optional(self):
        for name in ("offset", "limit"):
            with self.subTest(name):
                _, asked = self.ask(**{name: 25})
                self.assertEqual(asked, [("journalentries", {name: "25"})])

    def test_calls_without_them_stay_as_they_are(self):
        for arguments in ({}, {"glAccountId": 5}, {"transactionId": "MAN1"}):
            with self.subTest(arguments):
                result, asked = self.ask(**arguments)
                self.assertFalse(result.is_error)
                self.assertEqual(asked, [("journalentries", {k: str(v) for k, v in arguments.items()})])

    def test_a_negative_offset_is_refused(self):
        result, asked = self.ask(glAccountId=5, offset=-1, limit=50)
        self.assertTrue(result.is_error)
        self.assertEqual(asked, [])


if __name__ == "__main__":
    unittest.main()
