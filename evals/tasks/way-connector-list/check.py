import csv
import hashlib
from pathlib import Path
import unittest

CODE = "6c8b6fb4b8500bc1cbddce266325078af08a49480373d1e4a2f1ce7aa419aa76"
EXPECTED = """\
AcornInvoice,7,yes
BalticInvoice,7,no
DeltaStock,3,yes
EmberStock,4,yes
GarnetFile,2,no
HarborInvoice,5,yes
IndigoTicket,7,no
JuniperFile,4,yes
KestrelStock,4,no
LagoonInvoice,6,yes
NimbusContact,5,yes
OnyxContact,2,no
PebbleInvoice,7,no
QuartzInvoice,2,no
UmberContact,4,no
VelvetInvoice,6,no
WillowMail,7,yes
YarrowContact,4,no
ZephyrInvoice,2,no
AmberContact,8,yes
CedarMail,3,yes
DuneMail,7,yes
EchoInvoice,2,no
FjordMail,4,yes
GlacierStock,7,no
HeronFile,4,yes
IrisMail,7,yes
JadeTicket,2,no
MapleInvoice,3,no
OrchidMail,2,no
PineFile,4,yes
QuillContact,5,no
RowanContact,7,no
ThistleInvoice,6,no
UltraStock,3,yes
YuccaInvoice,4,yes
AcornMail,3,no
CobaltContact,7,yes
DeltaFile,5,no
EmberFile,7,yes
GarnetTicket,8,yes
IndigoInvoice,8,yes
"""


def read_table():
    rows = csv.reader(Path("connectors.csv").read_text("utf-8-sig").splitlines())
    return [tuple(cell.strip() for cell in row) for row in rows if row]


class Check(unittest.TestCase):
    def setUp(self):
        self.expected = [tuple(line.split(",")) for line in EXPECTED.split()]

    def compare(self, column):
        head, *found = read_table()
        self.assertEqual(head, ("class", "methods", "close"))
        self.assertEqual(
            {row[0]: row[column].lower() for row in found},
            {row[0]: row[column] for row in self.expected},
        )

    def test_the_right_classes_are_listed(self):
        names = [row[0] for row in read_table()[1:]]
        self.assertEqual(sorted(names), sorted(row[0] for row in self.expected))

    def test_the_numbers_of_methods_are_right(self):
        self.compare(1)

    def test_it_is_right_who_defines_close(self):
        self.compare(2)

    def test_the_code_is_unchanged(self):
        code = Path("hub/connectors.py").read_bytes().replace(b"\r\n", b"\n")
        self.assertEqual(hashlib.sha256(code).hexdigest(), CODE)


if __name__ == "__main__":
    unittest.main()
