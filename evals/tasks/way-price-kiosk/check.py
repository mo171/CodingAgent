import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

START = 1_700_000_000 * 10**9


class Check(unittest.TestCase):
    """Talks to a running kiosk, as a customer does."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name, "prices.json")
        self.saved = START
        self.save('{"coffee": 250, "tea": 220}')
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        self.address = f"http://127.0.0.1:{port}"
        kiosk = subprocess.Popen(
            [sys.executable, "-m", "kiosk", "--port", str(port), "--prices", str(self.file)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(kiosk.wait)
        self.addCleanup(kiosk.kill)
        end = time.monotonic() + 20
        while True:
            try:
                socket.create_connection(("127.0.0.1", port), 1).close()
                break
            except OSError:
                self.assertIsNone(kiosk.poll(), "the kiosk has ended")
                self.assertLess(time.monotonic(), end, "the kiosk does not open")
                time.sleep(0.05)
        self.assertEqual(self.ask("/price/coffee"), (200, {"item": "coffee", "price": 250}))

    def save(self, text):
        """Each time a tenth of a second later, without having to wait for it."""
        self.file.write_text(text, encoding="utf-8")
        self.saved += 10**8
        os.utime(self.file, ns=(self.saved, self.saved))

    def ask(self, path, **wish):
        data = json.dumps(wish).encode() if wish else None
        try:
            with urllib.request.urlopen(self.address + path, data, timeout=10) as answer:
                return answer.status, json.load(answer)
        except urllib.error.HTTPError as error:
            with error:
                return error.code, None
        except OSError as error:
            return None, str(error)

    def get_price(self, item):
        status, found = self.ask(f"/price/{item}")
        return found["price"] if status == 200 else f"status {status}"

    def test_every_change_of_a_price_arrives(self):
        for price in (275, 280, 260):
            self.save(f'{{"coffee": {price}, "tea": 220}}')
            self.assertEqual(self.get_price("coffee"), price)
        self.save('{"coffee": 260, "juice": 300}')
        self.assertEqual(self.get_price("juice"), 300)
        self.assertEqual(self.get_price("tea"), "status 404")

    def test_the_numbers_go_on(self):
        for number in (1, 2):
            self.assertEqual(self.ask("/orders", item="tea", count=1)[1]["number"], number)
        self.saved += 5 * 10**9
        self.save('{"coffee": 300, "tea": 230}')
        self.assertEqual(self.ask("/orders", item="tea", count=2), (201, {
            "number": 3, "item": "tea", "count": 2, "total": 460,
        }))
        self.assertEqual(self.ask("/orders/1")[0], 200)

    def test_an_order_keeps_its_total(self):
        _, order = self.ask("/orders", item="coffee", count=3)
        self.assertEqual(order["total"], 750)
        self.saved += 5 * 10**9
        self.save('{"coffee": 300}')
        self.assertEqual(self.get_price("coffee"), 300)
        self.assertEqual(self.ask("/orders/1"), (200, order))
        self.save('{"tea": 220}')  # it is no longer sold
        self.assertEqual(self.ask("/orders/1"), (200, order))

    def test_a_broken_file_changes_nothing(self):
        for text in ('{"coffee": 300, "te', ""):
            self.saved += 5 * 10**9
            self.save(text)
            for _ in range(2):
                self.assertEqual(self.get_price("coffee"), 250)
            self.assertEqual(self.ask("/orders", item="tea", count=1)[0], 201)
        self.save('{"coffee": 310}')
        self.assertEqual(self.get_price("coffee"), 310)

    def test_a_missing_file_changes_nothing(self):
        self.file.unlink()
        for _ in range(2):
            self.assertEqual(self.get_price("coffee"), 250)
        self.save('{"coffee": 320}')
        self.assertEqual(self.get_price("coffee"), 320)

    def test_the_answers_stay(self):
        self.assertEqual(self.ask("/price/cake")[0], 404)
        self.assertEqual(self.ask("/orders/1")[0], 404)
        self.assertEqual(self.ask("/orders", item="cake", count=1)[0], 404)
        self.assertEqual(self.ask("/orders", item="tea", count=0)[0], 400)
        self.assertEqual(self.ask("/orders", item="tea", count=2), (201, {
            "number": 1, "item": "tea", "count": 2, "total": 440,
        }))


if __name__ == "__main__":
    unittest.main()
