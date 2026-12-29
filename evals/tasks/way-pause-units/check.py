import unittest
from unittest import mock

from plant import belt, clock, crane, oven, press, queue, wash
from plant.door import Door
from jobs import night


class Check(unittest.TestCase):
    def run_steps(self, *steps):
        """What the steps wrote down, and how long each pause was."""
        log, pauses = [], []
        with mock.patch("time.sleep", pauses.append):
            for step in steps:
                step(log)
        return log, pauses

    def assert_pauses(self, expected, *steps):
        self.assertTrue(hasattr(clock, "pause"), "there is no pause")
        _, pauses = self.run_steps(*steps)
        self.assertEqual([round(pause, 6) for pause in pauses], expected)

    def test_the_clock_counts_in_milliseconds(self):
        self.assert_pauses(
            [1.5, 0, 0],
            lambda log: clock.pause(1500),
            lambda log: clock.pause(0),
            lambda log: clock.pause(-20),
        )

    def test_the_old_name_is_gone(self):
        self.assertFalse(hasattr(clock, "wait"))

    def test_the_press_takes_as_long_as_before(self):
        self.assert_pauses([1.5, 0.25, 0.25, 2], lambda log: press.stamp(log, "ab"))
        self.assert_pauses([1.5, 4, 2], lambda log: press.stamp(log, "a", careful=True))
        self.assert_pauses([1.8, 0.3, 3], lambda log: press.cool_down(log, 330))
        self.assert_pauses([5, 2], press.change_tool)
        self.assert_pauses([2.5, 2], lambda log: press.change_tool(log, 2.5))

    def test_the_oven_takes_as_long_as_before(self):
        self.assert_pauses([120, 120, 10], lambda log: oven.Oven(log).heat(2))
        self.assert_pauses([180, 0.75], lambda log: oven.Oven(log).bake(3))
        self.assert_pauses([30], lambda log: oven.Oven(log).bake(0.5, fan=False))
        self.assert_pauses([1], lambda log: oven.Oven(log).stop())

    def test_the_belt_and_the_crane_take_as_long_as_before(self):
        self.assert_pauses([2], lambda log: belt.Belt(log).move(5))
        self.assert_pauses([0.4, 0.4, 0.4, 2, 0.3], lambda log: belt.Belt(log).feed("abc"))
        self.assert_pauses([6, 0], belt.clear)
        self.assert_pauses([8, 8], lambda log: crane.Crane(log).lift(700))
        self.assert_pauses([3.2, 4], lambda log: crane.Crane(log).lift(200))
        self.assert_pauses([1, 4], lambda log: crane.Crane(log).lift(20))
        self.assert_pauses([0.2, 9, 4], lambda log: crane.Crane(log).test())

    def test_washing_and_the_queue_take_as_long_as_before(self):
        self.assert_pauses([20, 20, 0], lambda log: wash.wash(log, "cold"))
        self.assert_pauses([12.5, 7.5], lambda log: wash.wash(log, "warm", rounds=1))
        self.assert_pauses([10], lambda log: wash.drain(log, 80))
        self.assert_pauses([20, 10], lambda log: wash.drain(log, 160))
        self.assert_pauses([12], lambda log: queue.show(log, 2))
        self.assert_pauses([30, 12], lambda log: queue.show(log, 3))

    def test_the_night_takes_as_long_as_before(self):
        self.assert_pauses(
            [2.7, 1.2, 0, 3, 300, 12.5, 7.5, 45, 30, 15, 1, 1.25], night.run
        )

    def test_other_kinds_of_waiting_stay(self):
        def stop_early(log):
            hot = oven.Oven(log)
            hot.stop()
            hot.heat(3)

        log, _ = self.run_steps(
            lambda log: press.stamp(log, "a"),
            press.change_tool,
            lambda log: crane.Crane(log).lift(700),
            lambda log: crane.Crane(log).test(),
            lambda log: wash.drain(log, 80),
            lambda log: queue.show(log, 3),
            lambda log: Door("gate", log).wait(1.5),
            stop_early,
        )
        self.assertEqual(log, LOG)
        self.assertEqual(queue.wait(4), 48)


LOG = [
    "press door opens",
    "press door is held for 1.5 seconds",
    "press door closes",
    "stamp a",
    "up",
    "tool door opens",
    "tool door is held for 5 seconds",
    "tool changed",
    "tool door is held for 2 seconds",
    "tool door closes",
    "lift 700 kg",
    "gate opens",
    "gate is held for 8 seconds",
    "gate closes",
    "gate is held for 0.2 seconds",
    "gate is held for 9 seconds",
    "belt 10 m",
    "10.0 seconds to drain",
    "36 minutes",
    "sign: come back later",
    "gate is held for 1.5 seconds",
    "cold",
    "stopped",
]


if __name__ == "__main__":
    unittest.main()
