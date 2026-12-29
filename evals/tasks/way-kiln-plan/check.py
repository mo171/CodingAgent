from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class Check(unittest.TestCase):
    def start(self, plan):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder, "plan.txt")
            file.write_text(plan, encoding="utf-8")
            return subprocess.run(
                [sys.executable, "kiln.py", str(file)],
                capture_output=True,
                encoding="utf-8",
                timeout=20,
                check=False,
            )

    def assert_plan(self, plan, *expected):
        done = self.start(plan)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual([line.rstrip() for line in done.stdout.splitlines()], list(expected))

    def assert_mistake(self, line, plan):
        with self.subTest(plan):
            done = self.start(plan)
            self.assertEqual((done.returncode, done.stdout), (1, ""))
            self.assertRegex(done.stderr, rf"\Aline {line}:")
            self.assertEqual(len(done.stderr.strip().splitlines()), 1)

    def test_the_example(self):
        self.assert_plan(
            "; stoneware\nheat 150 to 600\nhold 30m\nagain 2\n  heat 90 to 1240\n  cool to 1000\nend\n",
            "00:00 heat 600",
            "03:52 hold 600",
            "04:22 heat 1240",
            "11:29 cool 1000",
            "13:29 heat 1240",
            "16:09 cool 1000",
            "18:09 end, hottest 1240",
        )

    def test_how_lines_are_written(self):
        self.assert_plan(
            "\n  ; only a comment\nHeat   60  TO 80;fast\n\t hold 5M  ; and 10m\n\nAGAIN 1\nEnd ; end",
            "00:00 heat 80",
            "01:00 hold 80",
            "01:05 end, hottest 80",
        )

    def test_heating(self):
        self.assert_plan(
            "heat 100 to 520\nheat 1 to 521\nheat 779 to 1300",
            "00:00 heat 520",
            "05:00 heat 521",
            "06:00 heat 1300",
            "07:00 end, hottest 1300",
        )

    def test_cooling_has_two_speeds(self):
        self.assert_plan(
            "heat 600 to 620\ncool to 455\ncool to 410\nheat 90 to 500\ncool to 455",
            "00:00 heat 620",
            "01:00 cool 455",
            "03:00 cool 410",
            "04:00 heat 500",
            "05:00 cool 455",
            "06:00 end, hottest 620",
        )
        self.assert_plan(
            "heat 600 to 620\ncool to 500", "00:00 heat 620", "01:00 cool 500", "02:00 end, hottest 620"
        )

    def test_holding(self):
        self.assert_plan(
            "hold 1h30m\nhold 2h\nhold 45m\nhold 90m",
            "00:00 hold 20",
            "01:30 hold 20",
            "03:30 hold 20",
            "04:15 hold 20",
            "05:45 end, hottest 20",
        )

    def test_blocks_in_blocks(self):
        self.assert_plan(
            "again 2\nhold 1m\nagain 3\nhold 2m\nend\nhold 5m\nend\nhold 1h",
            *("00:00 hold 20", "00:01 hold 20", "00:03 hold 20", "00:05 hold 20", "00:07 hold 20"),
            *("00:12 hold 20", "00:13 hold 20", "00:15 hold 20", "00:17 hold 20", "00:19 hold 20"),
            *("00:24 hold 20", "01:24 end, hottest 20"),
        )

    def test_a_begun_minute_counts_once(self):
        self.assert_plan(
            "heat 700 to 90\nheat 60 to 91\nheat 1000 to 501\ncool to 499\ncool to 498",
            "00:00 heat 90",
            "00:06 heat 91",
            "00:07 heat 501",
            "00:32 cool 499",  # 0.5 and 1.33 minutes
            "00:34 cool 498",
            "00:36 end, hottest 501",
        )
        # 250.5 + 0 and 0.5 minutes
        self.assert_plan(
            "heat 1200 to 1001\ncool to 500\nheat 60 to 501\ncool to 500",
            "00:00 heat 1001",
            "00:50 cool 500",
            "05:01 heat 501",
            "05:02 cool 500",
            "05:03 end, hottest 1001",
        )

    def test_more_than_a_day(self):
        self.assert_plan(
            "hold 26h5m\nhold 80h",
            "00:00 hold 20",
            "26:05 hold 20",
            "106:05 end, hottest 20",
        )

    def test_steps_that_change_nothing(self):
        self.assert_plan(
            "hold 0m\nheat 100 to 20\ncool to 20\nheat 60 to 80\nheat 5 to 80\nhold 0h0m\nhold 1m",
            "00:00 heat 80",
            "01:00 hold 80",
            "01:01 end, hottest 80",
        )
        self.assert_plan("", "00:00 end, hottest 20")

    def test_steps_that_are_not_understood(self):
        self.assert_mistake(4, "; plan\n\nhold 1h\nwait 1h\nhold 1h")
        for step in (
            *("heat 100", "heat to 600", "heat fast to 600", "heat 100 to 600 now", "heat 0 to 600"),
            *("cool 60 to 20", "cool", "hold", "hold 30", "hold 30m1h", "hold 1h 30m", "hold h"),
            *("again", "again 0\nend", "again two\nend", "heat -5 to 100", "heat 100 to 60.5"),
        ):
            self.assert_mistake(2, f"heat 60 to 40\n{step}")

    def test_impossible_temperatures(self):
        self.assert_mistake(2, "heat 60 to 40\nheat 60 to 39")
        self.assert_mistake(2, "heat 60 to 40\ncool to 41")
        self.assert_mistake(2, "\nheat 100 to 1301")
        # Only the second time it is too hot already.
        self.assert_mistake(3, "again 2\nhold 1m\nheat 60 to 100\nheat 60 to 200\nend")

    def test_blocks_that_do_not_fit(self):
        self.assert_mistake(3, "again 2\nend\nend")
        self.assert_mistake(2, "hold 1m\nagain 2\nhold 1m\nagain 2\nend")


if __name__ == "__main__":
    unittest.main()
