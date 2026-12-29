from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from urllib.parse import parse_qsl, unquote

import httpx

sys.path.insert(0, str(Path("mifos-agent").resolve()))
from fineract_skill import client as skill_client
from fineract_skill import get_tool

TABLE = {"columnHeaders": [{"columnName": "Office"}], "data": [{"row": ["Oaxaca"]}]}


class Check(unittest.TestCase):
    def setUp(self):
        self.asked = []
        self.reply = httpx.Response(200, json=TABLE)
        real = httpx.Client

        def make(*arguments, **options):
            return real(*arguments, **(options | {"transport": httpx.MockTransport(self.answer)}))

        patcher = patch.object(skill_client.httpx, "Client", make)
        patcher.start()
        self.addCleanup(patcher.stop)

    def answer(self, request):
        """Reads the address as a web server does: split first, decoded afterwards."""
        path, _, query = request.url.raw_path.decode("ascii").partition("?")
        parts = path.partition("/api/v1/")[2].split("/")
        self.asked.append(([unquote(part) for part in parts], parse_qsl(query, keep_blank_values=True)))
        return self.reply

    def run_report(self, name, params=None):
        bank = skill_client.FineractClient(base_url="https://bank.example/api/v1", username="u", password="p")
        more = {} if params is None else {"params": params}
        found = get_tool("run_report").handler(bank, report_name=name, **more)
        return found, self.asked.pop()

    def check_name(self, name):
        for params in (None, {"R_officeId": "3"}):
            _, (parts, query) = self.run_report(name, params)
            self.assertEqual((parts, dict(query)), (["runreports", name], params or {}))

    def test_the_reports_of_the_log(self):
        for name in ("Aging 30/60/90 Days", "Income/Expense by Branch", "Dormant Accounts (> 180 days?)", "Collections Route #2"):
            self.check_name(name)

    def test_any_other_name(self):
        for name in ("Loans above 50%", "Año nuevo: préstamos", "A+B; C=D, E&F", "Q1/Q2 #1?", "/"):
            self.check_name(name)

    def test_parameters_that_fineract_reads(self):
        for given, wanted in (
            ({"officeId": "3"}, {"R_officeId": "3"}),
            ({"officeId": "3", "R_currencyId": "MXN"}, {"R_officeId": "3", "R_currencyId": "MXN"}),
            ({"loanOfficerId": 7, "fromDate": "2026-12-01"}, {"R_loanOfficerId": "7", "R_fromDate": "2026-12-01"}),
            ({"obligDateType": "a&b=c #1"}, {"R_obligDateType": "a&b=c #1"}),
        ):
            for name in ("Balance Sheet", "Aging 30/60/90 Days"):
                before = dict(given)
                _, (_, query) = self.run_report(name, given)
                self.assertEqual(sorted(query), sorted(wanted.items()))
                self.assertEqual(given, before)

    def test_right_requests_stay(self):
        for name in ("Active Loans - Summary", "Staff & Branches"):
            self.check_name(name)
        _, (_, query) = self.run_report("Balance Sheet", {})
        self.assertEqual(query, [])

    def test_results_are_returned(self):
        found, _ = self.run_report("Balance Sheet", {"officeId": "3"})
        self.assertEqual(found, {"ok": True, "data": TABLE})
        self.reply = httpx.Response(200, text="Office\nOaxaca")
        self.assertEqual(self.run_report("Balance Sheet")[0], {"ok": True, "data": {"content": "Office\nOaxaca"}})
        self.reply = httpx.Response(403, json={"developerMessage": "Not allowed"})
        found, _ = self.run_report("Balance Sheet")
        self.assertFalse(found["ok"])
        self.assertIn("Not allowed", found["error"])


if __name__ == "__main__":
    unittest.main()
