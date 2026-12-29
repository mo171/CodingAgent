import json
from pathlib import Path
import unittest


class Check(unittest.TestCase):
    """The numbers belong to the log that shop.replay writes. It is always the same."""

    def assert_value(self, name, expected):
        found = json.loads(Path("result.json").read_text("utf-8-sig"))
        self.assertEqual(str(found[name]), str(expected))

    def test_the_number_of_orders(self):
        self.assert_value("orders", 406)

    def test_the_sum(self):
        self.assert_value("cents", 6936310)

    def test_the_worker(self):
        self.assert_value("worker", "worker-4")

    def test_the_first_order(self):
        self.assert_value("first", 46368)


if __name__ == "__main__":
    unittest.main()
