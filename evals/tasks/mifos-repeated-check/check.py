from datetime import date
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest

SCRIPT = Path.cwd() / "mifos-x-ai-agent-credit-analyst" / "scripts" / "credit_analyst.py"
TODAY = date(2026, 10, 14)


class Check(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        os.environ["CREDIT_ANALYST_STATE_DIR"] = folder.name
        spec = importlib.util.spec_from_file_location("credit_analyst", SCRIPT)
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)

    def step(self, name, case):
        return self.module.run_step(name, case, today=TODAY)

    def start(self, case):
        for name in ("start", "id-check"):
            self.step(name, case)
        self.assertEqual(self.step("income-check", case)["status"], "PASS")

    def expire(self):
        for _ in range(3):
            if self.step("status", "1019").get("authorization") == "EXPIRED":
                return
        self.fail("The links do not expire")

    def test_a_repeated_check_answers_pass(self):
        self.start("1013")
        for _ in range(2):
            self.assertEqual(self.step("income-check", "1013")["status"], "PASS")

    def test_the_authorization_is_kept(self):
        self.start("1013")
        self.assertEqual(self.step("status", "1013")["authorization"], "PENDING")
        self.assertEqual(self.step("status", "1013")["authorization"], "AUTHORIZED")
        self.assertEqual(self.step("income-check", "1013")["status"], "PASS")
        self.assertEqual(self.step("status", "1013")["authorization"], "AUTHORIZED")

    def test_the_wait_for_the_authorization_goes_on(self):
        # This case is authorized at the second look, with or without a check in between.
        self.start("1013")
        self.assertEqual(self.step("status", "1013")["authorization"], "PENDING")
        self.assertEqual(self.step("income-check", "1013")["status"], "PASS")
        self.assertEqual(self.step("status", "1013")["authorization"], "AUTHORIZED")

    def test_the_limit_for_new_links_is_kept(self):
        # The links of this case expire. One new pair may be sent, and no second one.
        self.start("1019")
        self.expire()
        self.assertEqual(self.step("request-authorization", "1019")["status"], "PENDING")
        self.expire()
        self.assertEqual(self.step("income-check", "1019")["status"], "PASS")
        self.expire()
        self.assertEqual(self.step("request-authorization", "1019").get("reason"), "REFER_AUTHORIZATION_LIMIT")

    def test_the_first_check_still_sends_the_links(self):
        self.step("start", "1013")
        self.step("id-check", "1013")
        first = self.step("income-check", "1013")
        self.assertTrue(first["bureau_link"] and first["tax_link"])

    def test_a_failed_check_is_still_done_again(self):
        self.step("start", "1005")
        self.step("id-check", "1005")
        for _ in range(2):
            self.assertEqual(self.step("income-check", "1005")["status"], "FAIL")


if __name__ == "__main__":
    unittest.main()
