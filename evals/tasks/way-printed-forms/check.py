from datetime import date
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

DAY, LATER = date(2026, 3, 5), date(2026, 11, 20)


def load(file):
    spec = importlib.util.spec_from_file_location("client_to_check", file)
    client = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(client)
    return client


class Check(unittest.TestCase):
    def setUp(self):
        self.client = load(Path("shipping/client.py"))

    def release(self, **entries):
        """The client in the zip file of a release that is made in a copy."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        place = Path(folder.name, "project")
        shutil.copytree(".", place, ignore=shutil.ignore_patterns(".git", "dist", "__pycache__"))
        for name, entry in entries.items():
            (place / "api" / f"{name}.json").write_text(json.dumps(entry), "utf-8")
        done = subprocess.run(
            [sys.executable, "release.py"], cwd=place, capture_output=True, timeout=60, check=False
        )
        self.assertEqual(done.returncode, 0, done.stderr.decode("utf-8", "replace"))
        [made] = (place / "dist").glob("*.zip")
        with zipfile.ZipFile(made) as archive:
            archive.extract("shipping/client.py", Path(folder.name, "out"))
        return load(Path(folder.name, "out", "shipping", "client.py"))

    def assert_sent(self, expected, call, *given, **named):
        sent = []
        getattr(self.client, call)(lambda *request: sent.append(request), *given, **named)
        self.assertEqual(sent, [expected])

    def test_days(self):
        days = {"first_day": "2026-03-05", "last_day": "2026-11-20", "town": "Oslo"}
        self.assert_sent(("GET", "/parcels", days), "find_parcels", DAY, LATER, "Oslo")
        moved = {"day": "2026-03-05", "reason": "rain"}
        self.assert_sent(("PUT", "/pickups/7", moved), "move_pickup", 7, DAY, reason="rain")
        parcel = {"to": "Oslo", "weight": 1000, "sent_on": "2026-03-05", "note": "x", "value": 5}
        self.assert_sent(
            ("POST", "/parcels", parcel),
            "create_parcel",
            "Oslo",
            1,
            sent_on=DAY,
            note="x",
            value=5,
        )

    def test_the_weight_of_a_parcel(self):
        for kilograms, grams in ((2.4, 2400), (0.0504, 50), (3, 3000)):
            parcel = {"to": "Oslo", "weight": grams, "sent_on": "2026-03-05", "note": "", "value": 0}
            self.assert_sent(
                ("POST", "/parcels", parcel), "create_parcel", "Oslo", kilograms, DAY, "", 0
            )

    def test_what_is_left_out_is_not_sent(self):
        parcel = {"to": "Oslo", "weight": 1000}
        self.assert_sent(("POST", "/parcels", parcel), "create_parcel", "Oslo", 1)
        days = {"first_day": "2026-03-05", "last_day": "2026-11-20"}
        self.assert_sent(("GET", "/parcels", days), "find_parcels", DAY, LATER)
        self.assert_sent(("PUT", "/pickups/7", {"day": "2026-03-05"}), "move_pickup", 7, DAY)
        pickup = {"day": "2026-03-05", "weight": 12500, "ring_twice": "no"}
        self.assert_sent(("POST", "/pickups", pickup), "order_pickup", DAY, 12.5, False)

    def test_all_of_it_after_a_release(self):
        self.client = self.release()
        self.test_days()
        self.test_the_weight_of_a_parcel()
        self.test_what_is_left_out_is_not_sent()

    def test_the_rest_stays(self):
        for client in (self.client, self.release()):
            self.client = client
            scale = {"shop": 4, "limit": 31.123}
            self.assert_sent(("GET", "/scales", scale), "get_scale", 4, 31.12345)
            self.assert_sent(("GET", "/parcels/12", {}), "get_parcel", 12)

    def test_a_new_call_still_needs_only_an_entry(self):
        entry = {"name": "drop", "about": "Drop it.", "method": "DELETE", "path": ["parcels", ":number"]}
        self.client = self.release(zzz=[entry | {"in_path": ["number"]}])
        self.assert_sent(("DELETE", "/parcels/3", {}), "drop", 3)


if __name__ == "__main__":
    unittest.main()
