import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest

os.environ["MCP_AGENT_PROFILE"] = "all"  # by default, the server shows only tools that read

from fastapi.testclient import TestClient
from fastmcp import Client

import mcp_server
from core import api_server
from tools.mcp_adapter import fineract_client

# How a service can say that it has done something: with nothing, or with a plain word
ACCEPTED = [(200, b""), (204, b""), (202, b""), (200, b"OK")]
FEE = ("apply_savings_fee", {"accountId": 8, "amount": 5, "chargeId": 4})
INTEREST = ("calc_post_interest", {"accountId": 8})
PHONE = ("update_mobile", {"clientId": 8, "newMobileNo": "5512345678"})
DELETION = ("delete_client_profile", {"clientId": 8})


class Bank(BaseHTTPRequestHandler):
    reply, record_status, changes = (200, b""), "Pending", []

    def answer(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        status, body = Bank.reply
        if self.command == "GET":
            status, body = 200, json.dumps({"id": 8, "status": {"value": Bank.record_status}}).encode()
        else:
            Bank.changes.append(self.path)
        if status is None:  # the connection breaks before there is an answer
            self.close_connection = True
            return
        self.send_response(status)
        if status != 204:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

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
        Bank.record_status, Bank.changes = "Pending", []

    def ask(self, tool):
        """Whether the assistant is told that it worked, and what it is told."""

        async def call():
            async with Client(mcp_server.mcp) as client:
                return await client.call_tool(*tool, raise_on_error=False)

        found = asyncio.run(call())
        return not found.is_error, " ".join(one.text for one in found.content)

    def check_accepted(self, *tools):
        for Bank.reply in ACCEPTED:
            for tool in tools:
                Bank.changes = []
                worked, text = self.ask(tool)
                self.assertTrue(worked, f"{tool[0]} after {Bank.reply}: {text}")
                self.assertNotIn("Connection failed", text)
                self.assertEqual(len(Bank.changes), 1)

    def test_accepted_postings(self):
        self.check_accepted(FEE, INTEREST)
        for Bank.reply in ACCEPTED:
            api = TestClient(api_server.app, raise_server_exceptions=False)
            reply = api.post("/api/savings/8/charge", json={"amount": 5, "charge_id": 4})
            self.assertEqual(reply.status_code, 200, reply.text)

    def test_accepted_changes(self):
        self.check_accepted(PHONE)

    def test_accepted_deletions(self):
        self.check_accepted(DELETION)

    def test_accepted_uploads(self):
        from PIL import Image, ImageDraw

        with tempfile.TemporaryDirectory() as place:
            photo = Path(place).resolve() / "id.png"
            image = Image.new("L", (512, 384), 245)
            for y in range(40, 340, 24):
                ImageDraw.Draw(image).line([(40, y), (420, y)], fill=20, width=2)
            image.save(photo)
            os.environ["MIFOSX_CAPTURE_DIR"] = str(photo.parent)
            self.addCleanup(os.environ.pop, "MIFOSX_CAPTURE_DIR")
            self.check_accepted(("upload_client_document", {"clientId": 8, "imagePath": str(photo), "force": True}))

    def test_two_steps_in_one_go(self):
        Bank.record_status = "Submitted and pending approval"
        for Bank.reply in ACCEPTED:
            Bank.changes = []
            worked, text = self.ask(("approve_disburse_loan", {"loanId": 8}))
            self.assertTrue(worked, text)
            self.assertEqual([one.partition("command=")[2] for one in Bank.changes], ["approve", "disburse"])

    def test_real_trouble_is_still_an_error(self):
        refusal = json.dumps({"developerMessage": "The account is frozen"}).encode()
        for Bank.reply, said in (((403, refusal), "The account is frozen"), ((500, b""), "500"), ((None, b""), "Connection failed")):
            for tool in (FEE, PHONE, DELETION):
                worked, text = self.ask(tool)
                self.assertFalse(worked, f"{tool[0]} after {Bank.reply}")
                self.assertIn(said, text)
        fineract_client.base_url = "http://127.0.0.1:9"  # nobody listens there
        worked, text = self.ask(FEE)
        self.assertFalse(worked)
        self.assertIn("Connection failed", text)

    def test_answers_are_still_returned(self):
        Bank.reply = (200, b'{"resourceId": 4711}')
        for tool in (FEE, INTEREST, PHONE, DELETION):
            worked, text = self.ask(tool)
            self.assertTrue(worked)
            self.assertIn("4711", text)


if __name__ == "__main__":
    unittest.main()
