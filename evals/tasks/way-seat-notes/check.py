import random
import unittest

ROWS = "ABCDEFGHJKLMNP"


def seats(rows, *numbers):
    return [(row, number) for row in rows for number in numbers]


class Check(unittest.TestCase):
    def setUp(self):
        import seats as module

        self.module = module

    def assert_read(self, text, expected):
        with self.subTest(text):
            found = [tuple(seat) for seat in self.module.read(text)]
            self.assertEqual(found, sorted(expected))

    def test_seats_and_ranges(self):
        self.assert_read("B7", seats("B", 7))
        self.assert_read("B7-10", seats("B", 7, 8, 9, 10))
        self.assert_read("b10 - 7 , a 24", seats("B", 7, 8, 9, 10) + [("A", 24)])
        self.assert_read("P3,B2,P3,P2-4", [("B", 2)] + seats("P", 2, 3, 4))

    def test_the_row_goes_on(self):
        self.assert_read("B7,9,11-13", seats("B", 7, 9, 11, 12, 13))
        self.assert_read("B7,D1,2", [("B", 7), ("D", 1), ("D", 2)])
        self.assert_read("C-E/7,12", seats("CDE", 7, 12))
        self.assert_read("C-E/7,D8,9", seats("CDE", 7) + seats("D", 8, 9))

    def test_whole_rows(self):
        self.assert_read("f", seats("F", *range(1, 25)))
        self.assert_read("F,3,G1", seats("F", *range(1, 25)) + [("G", 1)])

    def test_several_rows(self):
        self.assert_read("C-E", seats("CDE", *range(1, 25)))
        self.assert_read("e-c / 9-7", seats("CDE", 7, 8, 9))
        self.assert_read("H-J/1", seats("HJ", 1))
        self.assert_read("M-P/2,4", seats("MNP", 2, 4))

    def test_odd_and_even(self):
        self.assert_read("F odd", seats("F", *range(1, 25, 2)))
        self.assert_read("B7-13 odd, 2-5", seats("B", 2, 3, 4, 5, 7, 9, 11, 13))
        self.assert_read("C-E/1-4EVEN,9", seats("CDE", 2, 4, 9))
        self.assert_read("A-B even", seats("AB", *range(2, 25, 2)))
        self.assert_read("F1-6,!2-6 even", seats("F", 1, 3, 5))
        self.assert_read("F2 odd", [])

    def test_without(self):
        self.assert_read("F1-6,!3-5,4", seats("F", 1, 2, 4, 6))
        self.assert_read("A-C/1-3,!B,4", seats("AC", 1, 2, 3) + [("B", 4)])
        self.assert_read("!B1,B1,2", seats("B", 1, 2))
        self.assert_read("A1-3,!A-B/2", seats("A", 1, 3))

    def test_mistakes_name_their_part(self):
        self.assertTrue(issubclass(self.module.SeatError, ValueError))
        for text, part in {
            **{"I3": 1, "A1,O": 2, "A1,Q2": 2, "A0": 1, "A1,2,25": 3, "A20-25": 1, "H-I/3": 1},
            **{"7,A1": 1, "!7": 1, "odd": 1, ",A1": 1, "A1,,A2": 2, "A1,": 2, ",": 1, "A1,!": 2},
            **{"A1-": 1, "A1-2-3": 1, "A1,B?": 2, "A1;B2": 1, "A-C7": 1, "A/7": 1, "A-C/": 1},
            **{"A1,!!2": 2, "A1 odd even": 1, "A1,AB": 2, "A1-B2": 1, "A1,-3": 2},
        }.items():
            with self.subTest(text):
                with self.assertRaises(self.module.SeatError) as caught:
                    self.module.read(text)
                self.assertEqual(caught.exception.part, part)

    def test_no_seats_are_no_mistake(self):
        self.assert_read("", [])
        self.assert_read("   ", [])

    def assert_written(self, given, expected):
        self.assertEqual(self.module.write(given), expected)

    def test_writing_seats(self):
        self.assert_written([], "")
        self.assert_written(seats("B", 6, 1, 4, 2, 5, 1), "B1,2,4-6")
        self.assert_written(seats("P", 1) + seats("B", 9, 7), "B7,9,P1")
        self.assert_written(seats("F", *range(24, 0, -1)), "F")
        self.assert_written(seats("F", *range(1, 24)) + [("G", 24)], "F1-23,G24")

    def test_writing_seats_that_do_not_exist(self):
        for wrong in (("I", 1), ("A", 0), ("A", 25), ("Z", 3)):
            with self.subTest(wrong), self.assertRaises(self.module.SeatError) as caught:
                self.module.write([("A", 1), wrong])
            self.assertIsNone(caught.exception.part)

    def test_writing_rows_together(self):
        self.assert_written(seats("EDC", 7, 8, 9, 12), "C-E/7-9,12")
        self.assert_written(seats("CDE", *range(1, 25)) + [("A", 2)], "A2,C-E")
        self.assert_written(seats("HJ", 3), "H-J/3")
        self.assert_written(seats("ABD", 3) + seats("E", 3, 4), "A-B/3,D3,E3,4")
        self.assert_written(seats("NP", *range(1, 25)), "N-P")

    def test_there_and_back(self):
        chance = random.Random(5)
        for _ in range(200):
            some = {number for number in range(1, 25) if chance.random() < 0.6}
            given = sorted(
                (row, number)
                for row in ROWS
                for number in chance.choice([(), some, range(1, 25), {chance.randint(1, 24)}])
            )
            text = self.module.write(given)
            self.assertEqual([tuple(seat) for seat in self.module.read(text)], given, text)


if __name__ == "__main__":
    unittest.main()
