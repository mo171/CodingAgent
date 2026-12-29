import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from tools.domains import documents
from tools.mcp_adapter import fineract_client

# In a process of its own: the variable may be read at any moment, also at the start.
PHOTO_TOOLS = """
import json, sys
from tools.domains import documents
from tools.mcp_adapter import fineract_client
sent = []
fineract_client.execute_multipart = lambda endpoint, form, path, *_: sent.append(str(path)) or {"resourceId": 1}
results = []
for path in json.load(sys.stdin):
    sent.clear()
    checked = documents.validate_capture_quality.func(path)
    uploaded = documents.upload_client_document.func(42, path, force=True)
    results.append([checked.get("error"), uploaded.get("error"), len(sent)])
print("RESULT" + json.dumps(results))
"""


def make_photo(file):
    from PIL import Image, ImageDraw

    file.parent.mkdir(parents=True, exist_ok=True)
    image = Image.new("L", (512, 384), 245)
    for y in range(40, 340, 24):
        ImageDraw.Draw(image).line([(40, y), (420, y)], fill=20, width=2)
    image.save(file)
    return str(file)


class Check(unittest.TestCase):
    def verify(self, identifiers=(), record=None, **fields):
        """What the tool says about a paper, for a client with this record."""
        ids = identifiers if isinstance(identifiers, dict) else [{"documentKey": key} for key in identifiers]

        def get(endpoint, *_, **__):
            return ids if endpoint.endswith("/identifiers") else {"id": 42} | (record or {})

        with patch.object(fineract_client, "execute_get", side_effect=get):
            return documents.verify_client_details.func(42, **fields)

    def compare(self, field, **case):
        return self.verify(**case)["fields"][field]["verdict"]

    def compare_names(self, paper, **record):
        return self.compare("full_name", record=record, fullName=paper)

    def compare_phones(self, paper, on_record):
        return self.compare("mobile_no", record={"mobileNo": on_record}, mobileNo=paper)

    def use_photos(self, folder, paths):
        env = os.environ | {"MIFOSX_CAPTURE_DIR": str(folder), "PYTHONPATH": os.pathsep.join(sys.path)}
        done = subprocess.run(
            [sys.executable, "-c", PHOTO_TOOLS],
            input=json.dumps(paths),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertIn("RESULT", done.stdout, done.stderr[-2000:])
        return json.loads(done.stdout.rpartition("RESULT")[2])

    def setUp(self):
        place = tempfile.TemporaryDirectory()
        self.addCleanup(place.cleanup)
        self.top = Path(place.name).resolve()
        self.folder = self.top / "photos"

    def test_part_of_a_name_needs_a_review(self):
        for paper in ("Ana Lopez", "Ana", "lopez ruiz"):
            self.assertEqual(self.compare_names(paper, displayName="Ana Maria Lopez Ruiz"), "REVIEW", paper)

    def test_an_equal_name_wins(self):
        for shown in ("Reyyapa Reddy", "Reyyappa Kumar Reddy"):
            verdict = self.compare_names("Reddy Reyyappa", displayName=shown, firstname="Reyyappa", lastname="Reddy")
            self.assertEqual(verdict, "MATCH", shown)

    def test_separators_in_an_id_number(self):
        for paper in ("AB12345678", "ab 1234-5678", "AB-1234-5678", "AB.123.456.78"):
            self.assertEqual(self.compare("national_id", identifiers=["X-1", "AB-1234-5678"], nationalId=paper), "MATCH", paper)
        self.assertEqual(self.compare("national_id", identifiers=["AB12345678"], nationalId="AB-1234-5678"), "MATCH")
        for paper in ("AB12345679", "AB1234567", "12345678"):
            self.assertEqual(self.compare("national_id", identifiers=["AB-1234-5678"], nationalId=paper), "MISMATCH", paper)

    def test_a_phone_number_matches_in_full(self):
        for paper, on_record in (("345678", "5512345678"), ("5512345678", "345678"), ("5512345679", "5512345678")):
            self.assertEqual(self.compare_phones(paper, on_record), "MISMATCH", (paper, on_record))
        for paper, on_record in (
            ("+52 55 1234 5678", "5512345678"),
            ("55-1234-5678", "+525512345678"),
            ("+1 212 555 0100", "2125550100"),
            ("77 123 45 67", "+380771234567"),
        ):
            self.assertEqual(self.compare_phones(paper, on_record), "MATCH", (paper, on_record))

    def test_id_numbers_that_cannot_be_read(self):
        trouble = {"error": "Fineract Error: maintenance until noon", "status_code": 503}
        result = self.verify(trouble, {"displayName": "Ana Lopez"}, nationalId="AB1", fullName="Ana Lopez")
        self.assertIn("maintenance until noon", str(result.get("error")))

    def test_photos_only_from_the_folder(self):
        inside = [make_photo(self.folder / "a.png"), make_photo(self.folder / "today/b.png")]
        other = make_photo(self.top / "private/c.png")
        beside = make_photo(self.top / "photos-old/d.png")
        (self.folder / "link.png").symlink_to(other)
        (self.folder / "linked").symlink_to(self.top / "private")
        outside = [
            other,
            beside,
            f"{self.folder}/../private/c.png",
            str(self.folder / "link.png"),
            str(self.folder / "linked/c.png"),
        ]
        for path, (checked, uploaded, sent) in zip(inside, self.use_photos(self.folder, inside), strict=True):
            self.assertEqual((checked, uploaded, sent), (None, None, 1), path)
        for path, (checked, uploaded, sent) in zip(outside, self.use_photos(self.folder, outside), strict=True):
            self.assertTrue(checked and uploaded and not sent, path)

    def test_the_error_does_not_tell_if_a_file_exists(self):
        self.folder.mkdir()
        paths = [make_photo(self.top / "private/there.png"), str(self.top / "private/gone.png"), str(self.top / "private")]
        errors = [
            [str(error).replace(path, "PATH").replace(Path(path).name, "NAME") for error in found[:2]]
            for path, found in zip(paths, self.use_photos(self.folder, paths), strict=True)
        ]
        self.assertNotIn("None", errors[0])
        self.assertEqual(errors[0], errors[1])
        self.assertEqual(errors[0], errors[2])

    def test_what_was_right_stays(self):
        self.assertEqual(self.compare_names("LOPEZ, Ana María", displayName="Ana Maria Lopez"), "MATCH")
        self.assertEqual(self.compare_names("Reyyapa Reddy", displayName="Reyyappa Reddy"), "REVIEW")
        self.assertEqual(self.compare_names("Peter Smith", displayName="Ana Lopez"), "MISMATCH")
        self.assertEqual(self.compare("national_id", nationalId="AB1"), "NO_SOURCE_DATA")
        without_ids = self.verify({"error": "HTTP 503"}, {"displayName": "Ana Lopez"}, fullName="Ana Lopez")
        self.assertEqual(without_ids["overall"], "VERIFIED")
        self.folder.mkdir()
        [(checked, _, sent)] = self.use_photos(self.folder, [str(self.folder / "gone.png")])
        self.assertTrue(checked)
        self.assertEqual(sent, 0)


if __name__ == "__main__":
    unittest.main()
