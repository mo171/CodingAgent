from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import unittest

from fastmcp.exceptions import ToolError

import mcp_server
from tools.mcp_adapter import fineract_client

LOANS = {
    "approve_disburse_loan": {},
    "reject_loan": {},
    "make_repayment": {"amount": 10},
    "apply_loan_fee": {"feeAmount": 10},
    "waive_loan_interest": {"amount": 10},
    "undo_approval": {},
    "undo_disbursal": {},
    "reschedule_loan_app": {"rescheduleFromDate": "15 March 2027", "extraTerms": 2},
    "update_existing_loan": {"months": 6},
    "delete_loan_app": {},
}
SAVINGS = {"deposit": {"amount": 10}, "withdraw": {"amount": 10}}
CLIENTS = {
    "get_client_accts": {},
    "update_existing_client": {"firstname": "Ana"},
    "delete_client_profile": {},
}
ALL = [
    *((name, {"loanId": 42} | more) for name, more in LOANS.items()),
    *((name, {"accountId": 42} | more) for name, more in SAVINGS.items()),
    *((name, {"clientId": 42} | more) for name, more in CLIENTS.items()),
]
BY_NAME = [("search_clients", {"nameQuery": "Ana"}), ("get_client_accts", {"nameQuery": "Ana"})]

# What Fineract answers when it cannot say anything about the record
TROUBLE = [
    (503, "Service not available, maintenance until noon"),
    (500, "The database of the tenant does not exist"),
    (502, "The upstream host was not found"),
    (401, "Invalid authentication details"),
    (429, "Too many requests, slow down"),
]
NO_CLIENT = "client found for name"


class Bank(BaseHTTPRequestHandler):
    status, body, written = 200, b"{}", []

    def answer(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.command != "GET":
            Bank.written.append(self.path)
        self.send_response(Bank.status)
        self.send_header("Content-Length", str(len(Bank.body)))
        self.end_headers()
        self.wfile.write(Bank.body)

    do_GET = do_POST = do_PUT = do_DELETE = answer

    def log_message(self, *_):
        pass


class Check(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Bank)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        fineract_client.base_url = f"http://127.0.0.1:{self.server.server_port}"
        fineract_client.username, fineract_client.password = "mifos", "test"
        Bank.written = []

    def let_answer(self, status, body):
        Bank.status = status
        Bank.body = body if isinstance(body, bytes) else json.dumps(body).encode()

    def call(self, name, arguments):
        tool = getattr(mcp_server, name)
        try:
            return getattr(tool, "fn", tool)(**arguments)
        except (ToolError, RuntimeError, ValueError) as error:
            return {"error": str(error)}

    def check_trouble(self, tools):
        faults = []
        for status, text in TROUBLE:
            self.let_answer(status, {"developerMessage": text})
            for name, arguments in tools:
                error = str(self.call(name, arguments).get("error"))
                if text not in error or "42 not found" in error or NO_CLIENT in error:
                    faults.append(f"{name} after {status}: {error}")
        fineract_client.base_url = "http://127.0.0.1:9"  # nobody listens there
        for name, arguments in tools:
            error = self.call(name, arguments).get("error")
            if not error or "42 not found" in error or NO_CLIENT in error:
                faults.append(f"{name} without a connection: {error}")
        self.assertEqual(faults, [])
        self.assertEqual(Bank.written, [])

    def test_loan_tools_tell_the_real_error(self):
        self.check_trouble([one for one in ALL if one[0] in LOANS])

    def test_savings_tools_tell_the_real_error(self):
        self.check_trouble([one for one in ALL if one[0] in SAVINGS])

    def test_client_tools_tell_the_real_error(self):
        self.check_trouble([one for one in ALL if one[0] in CLIENTS])

    def test_the_search_by_name_tells_the_real_error(self):
        self.check_trouble(BY_NAME)

    def test_a_missing_record_is_still_reported_as_missing(self):
        bodies = [{"developerMessage": "The requested resource is not available."}, b"<html>gone</html>"]
        for body in bodies:
            self.let_answer(404, body)
            for name, arguments in ALL:
                self.assertIn("42 not found", self.call(name, arguments).get("error", ""), name)
        self.assertEqual(Bank.written, [])

    def test_a_name_that_nobody_has(self):
        self.let_answer(200, [])
        self.assertEqual(self.call(*BY_NAME[0])["clients"], [])
        self.assertIn(NO_CLIENT, self.call(*BY_NAME[1])["error"])

    def test_the_tools_still_work(self):
        self.let_answer(200, {"id": 42, "status": {"value": "Active"}, "resourceId": 7})
        self.assertNotIn("error", self.call("make_repayment", {"loanId": 42, "amount": 10}))
        self.assertNotIn("error", self.call("deposit", {"accountId": 42, "amount": 10}))
        self.assertEqual(len(Bank.written), 2)
        self.let_answer(200, [{"entityId": 5, "entityName": "Ana"}])
        self.assertEqual(self.call(*BY_NAME[0])["clients"][0]["clientId"], 5)


if __name__ == "__main__":
    unittest.main()
