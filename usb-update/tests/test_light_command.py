"""The additional DDC commands: runs the machine code of the patch together with the tools."""

import contextlib
import io
import unittest
from unittest import mock

import ddc
from lgmonitor import light_command as code
from lgmonitor import light_control
from lgmonitor.errors import MonitorError
from lgmonitor.monitor import VCP_LIGHT, VCP_PAIR
from lgmonitor.video_cable import number_monitors

from . import support
from .simulated_display import SimulatedDisplay, light_of, original_level, pair_for_brightness

DARK = 1  # the internal value for "no light"
DARK_PAIR = (20, 0)
TOLERANCE = 1.07  # one step of the fade


def expected_light(value):
    """What the firmware must make of a value of E1, 0 to 10000."""
    if value == 0:
        return DARK
    whole = min(99, value // 100)
    level, next_level = original_level(whole), original_level(whole + 1)
    level_100 = 100 * level + (next_level - level) * (value - 100 * whole)
    current_256 = min(255 * 256, min(value, 1600) ** 2 * 256 // 10000)
    return max(20, (level_100 * current_256 + 12800) // 25600)


@support.for_each_model
class ConversionTest(support.ModelTestCase):
    """The value of E1 -> light, inside the firmware."""

    def setUp(self):
        self.display = SimulatedDisplay(self.model, 50)

    def convert(self, value):
        display = self.display
        untouched = 7777
        display.memory.write(display.hooks.state_variable + code.ST_WANTED, untouched, 2)
        display.handle_set([0x51, 0x84, 0x03, VCP_LIGHT, value >> 8, value & 0xFF])
        result = display.state(code.ST_WANTED)
        return None if result == untouched else result

    def test_every_value(self):
        lights = [self.convert(value) for value in range(10001)]
        self.assertEqual(lights, [expected_light(value) for value in range(10001)])
        self.assertEqual(lights, sorted(lights), "a higher value must never be darker")
        self.assertEqual((lights[0], lights[1], lights[-1]), (DARK, 20, code.MAX_LIGHT))
        for brightness in range(1, 101):
            same = light_of(pair_for_brightness(brightness))
            self.assertEqual(lights[100 * brightness], same, "at brightness %d" % brightness)

    def test_other_values(self):
        for value in (10001, 20000, 65534):
            self.assertIsNone(self.convert(value))
        self.assertEqual(self.convert(code.LIGHT_OFF), 0)


class DarkTestCase(support.ModelTestCase):
    """No light at all, and back."""

    lose_every = None

    def check(self, brightness, first_position):
        display = SimulatedDisplay(self.model, brightness, self.lose_every)
        monitor = display.monitor()
        if first_position is not None:
            light_control.set_light(monitor, first_position)
            display.settle()

        # goes dark without getting brighter on the way
        before = light_of(display.shown)
        display.history = [display.shown]
        light_control.set_light(monitor, 0)
        display.settle()
        self.assertEqual(display.shown, DARK_PAIR)
        self.assertLessEqual(max(map(light_of, display.history)), before * TOLERANCE)
        pair = monitor.get_vcp(VCP_PAIR)
        self.assertEqual((pair.high, pair.low), DARK_PAIR)

        # stays dark when it is sent again and when the brightness is changed in the menu
        display.history = []
        light_control.set_light(monitor, 0)
        display.brightness = 50
        display.settle(20)
        self.assertEqual(max(map(light_of, display.history)), 0)
        display.brightness = brightness

        # wakes up without a flash
        display.history = [display.shown]
        light_control.set_light(monitor, 1.9)
        display.settle()
        wanted = expected_light(190)
        self.assertAlmostEqual(light_of(display.shown) / wanted, 1, delta=0.05)
        self.assertLessEqual(max(map(light_of, display.history)), wanted * TOLERANCE)

        light_control.set_light(monitor, 0)
        display.settle()
        self.assertEqual(light_of(display.shown), 0)
        light_control.release_light(monitor)
        display.settle()
        self.assertEqual(display.shown, display.own_pair())
        self.assertEqual(monitor.get_vcp(VCP_PAIR).value, 0)

    def test_from_everywhere(self):
        for brightness in (0, 1, 2, 5, 10, 16, 40, 100):
            for first_position in (None, 0, 0.5, 1.2, 2.9, 5, 8.6, 100):
                with self.subTest(brightness=brightness, first_position=first_position):
                    self.check(brightness, first_position)


@support.for_each_model
class DarkTest(DarkTestCase):
    pass


@support.for_each_model
class DarkWithLostMessagesTest(DarkTestCase):
    lose_every = 7


del DarkTestCase  # only a base class


@support.for_each_model
class ReleaseTest(support.ModelTestCase):
    def test_lost_messages(self):
        """After set_pair the light command answers "off" already, which hides a lost message."""
        for pair in (DARK_PAIR, (68, 255), (24, 4), None):
            for brightness in (0, 9, 50):
                for lost in range(1, 5):
                    with self.subTest(pair=pair, brightness=brightness, lost=lost):
                        display = SimulatedDisplay(self.model, brightness)
                        monitor = display.monitor()
                        if pair:
                            light_control.set_pair(monitor, *pair)
                            display.settle()
                            self.assertEqual(display.shown, pair)
                        display.lose_next_sets = lost
                        light_control.release_light(monitor)
                        display.settle()
                        self.assertEqual(display.shown, display.own_pair())
                        self.assertEqual(display.state(code.ST_ACTIVE), 0)

    def test_values_out_of_range(self):
        monitor = SimulatedDisplay(self.model, 50).monitor()
        for position in (-1, -0.01, 100.01, 545, float("nan"), float("inf")):
            with self.assertRaises(MonitorError):
                light_control.set_light(monitor, position)
        for pair in ((19, 1), (256, 1), (20, 256), (110, 255), (20, -1)):
            with self.assertRaises(MonitorError):
                light_control.set_pair(monitor, *pair)
        for brightness in (-1, 101):
            with self.assertRaises(MonitorError):
                light_control.set_brightness(monitor, brightness)


class NumberMonitorsTest(unittest.TestCase):
    PATH = "/arm-io/dcpext%d/dispext%d:dcpav-service-epic:0/DCPAVServiceProxy"

    def number(self, *outputs):
        return number_monitors([(self.PATH % (n, n), "on %d" % n) for n in outputs])

    def test_number_is_the_display_output(self):
        expected = [(1, "on 0"), (2, "on 1"), (4, "on 3")]
        self.assertEqual(self.number(3, 1, 0), expected)
        self.assertEqual(self.number(0, 1, 3), expected)
        self.assertEqual(self.number(3, 1), expected[1:])
        self.assertEqual(self.number(), [])

    def test_unknown_paths(self):
        self.assertEqual(number_monitors([("odd", "a"), ("odd", "b")]), [(1, "a"), (2, "b")])


@support.for_each_model
class CommandLineTest(support.ModelTestCase):
    """ddc.py with two monitors of the same model and one that does not answer."""

    def setUp(self):
        self.displays = {n: SimulatedDisplay(self.model, 30) for n in (1, 2, 4)}
        self.displays[4].silent = True
        monitors = [(number, display.monitor()) for number, display in self.displays.items()]
        patcher = mock.patch.object(ddc, "connected_monitors", return_value=monitors)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_command(self, *arguments):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            ddc.main([str(argument) for argument in arguments])
        return output.getvalue()

    def test_changes_only_the_chosen_monitor(self):
        for number, other_number in ((1, 2), (2, 1)):
            display, other = self.displays[number], self.displays[other_number]
            other_pair = other.shown
            self.run_command("precise", number, 2.3)
            display.settle()
            self.assertAlmostEqual(light_of(display.shown) / expected_light(230), 1, delta=0.03)
            self.run_command("rough", number, 40)
            self.assertEqual((display.brightness, other.brightness), (40, 30))
            self.run_command("precise", number, "off")
            display.settle()
            self.assertEqual(display.shown, display.own_pair())
            self.assertEqual(other.shown, other_pair)
            self.run_command("rough", number, 30)
            display.settle()

    def test_list(self):
        self.run_command("precise", 2, 2.3)
        self.displays[2].settle()
        output = self.run_command()
        self.assertIn("1: %s, firmware %s" % (self.model.name, self.model.version_text), output)
        self.assertIn("precise  off", output)
        self.assertIn("precise  2.30, level", output)
        self.assertIn("4: no usable answer", output)

    def test_refusals(self):
        for number in (0, 3, 4):
            with self.assertRaises(MonitorError):
                self.run_command("precise", number, 5)
        for wrong in (
            ("rough", 1, 10.5),
            ("rough", 1, "off"),
            ("precise", self.model.name, 5),
            ("precise", 1, "much"),
            ("precise", 1),
        ):
            with self.assertRaises(SystemExit) as result:
                self.run_command(*wrong)
            self.assertEqual(result.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
