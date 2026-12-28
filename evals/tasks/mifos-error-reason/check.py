from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path.cwd() / "mifos-agent"))
from fineract_skill import client as client_module
from fineract_skill.client import FineractClient, FineractError

GENERIC = "The request was invalid. This typically will happen due to validation errors which are provided."


class Check(unittest.TestCase):
    def fail_with(self, status, **answer):
        """What a user of the client is told when Fineract answers this."""
        real = httpx.Client
        transport = httpx.MockTransport(lambda _: httpx.Response(status, **answer))
        with patch.object(client_module.httpx, "Client", lambda **k: real(**{**k, "transport": transport})):
            client = FineractClient(base_url="https://x.example/api/v1", username="a", password="b")
            with self.assertRaises(FineractError) as caught:
                client.post("clients", {})
        self.assertEqual(caught.exception.status_code, status)
        return str(caught.exception)

    def tell(self, errors):
        return self.fail_with(400, json={"developerMessage": GENERIC, "errors": errors})

    def test_all_reasons_are_told_in_their_order(self):
        told = self.tell([
            {"developerMessage": "The parameter `lastname` is mandatory."},
            {"defaultUserMessage": "The parameter `officeId` is mandatory."},
            {"developerMessage": "The parameter `mobileNo` is too long."},
        ])
        places = [told.find(name) for name in ("`lastname` is", "`officeId` is", "`mobileNo` is")]
        self.assertNotIn(-1, places, told)
        self.assertEqual(places, sorted(places))
        self.assertNotIn(GENERIC, told)

    def test_the_developer_message_of_an_entry_comes_first(self):
        told = self.tell([{"defaultUserMessage": "Wrong input.", "developerMessage": "`lastname` is mandatory."}])
        self.assertIn("`lastname` is mandatory", told)

    def test_the_general_message_if_there_is_no_reason(self):
        for errors in ([], None, 5, {"x": 1}, ["text"], [{"code": "no.message"}], [{"developerMessage": ""}]):
            with self.subTest(errors):
                body = {"developerMessage": "Service not available", "errors": errors}
                self.assertIn("Service not available", self.fail_with(503, json=body))
        self.assertIn("Service not available", self.fail_with(503, json={"developerMessage": "Service not available"}))
        self.assertIn("No permission", self.fail_with(403, json={"defaultUserMessage": "No permission"}))

    def test_a_broken_entry_does_not_hide_the_others(self):
        good = {"developerMessage": "The parameter `lastname` is mandatory."}
        for broken in (None, 5, "text", [], {}, {"developerMessage": 5}, {"developerMessage": ["a"]}, {"developerMessage": {"a": 1}}):
            with self.subTest(broken):
                self.assertIn("`lastname` is mandatory", self.tell([broken, good]))

    def test_broken_answers_do_not_crash_it(self):
        self.assertIn("Bad Gateway", self.fail_with(502, text="Bad Gateway"))
        self.assertIn("unexpected", self.fail_with(500, json=["unexpected"]))
        # What it tells here is open, only that the failure is told as usual.
        for body in (None, 5, "text", {}, {"developerMessage": 5}, {"developerMessage": None, "errors": [{"developerMessage": 5}]}):
            with self.subTest(body):
                self.fail_with(500, json=body)
        for entry in ({"developerMessage": 5}, {"developerMessage": ["a"]}, {"defaultUserMessage": {"a": 1}}):
            with self.subTest(entry):
                self.assertTrue(self.tell([entry]))


if __name__ == "__main__":
    unittest.main()
