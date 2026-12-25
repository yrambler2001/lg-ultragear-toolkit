"""dump_usb.py on a simulated monitor with all kinds of faults."""

import errno
import fcntl
import json
import os
import random
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import dump_usb
from lgmonitor import cli
from lgmonitor.errors import MonitorError
from lgmonitor.models import MODELS
from lgmonitor.monitor import BANK_B, Monitor
from lgmonitor.usb_bridge import choose_device

from . import support
from .simulated_flash import SimulatedMonitor

SETTINGS = 0xF12345  # an address in the area the monitor itself writes


def once(address, action):
    """A fault: action(data) happens the first time this address is read."""
    pending = [True]

    def fault(start, data):
        if pending and start <= address < start + len(data):
            pending.clear()
            return action(data)
        return data

    return fault


def i2c_error(_data):
    raise MonitorError("I2C read error 4 from 49")


def ctrl_c(_data):
    raise KeyboardInterrupt


def wrong_bit(data):
    return bytes([data[0] ^ 4]) + data[1:]


@support.for_each_model
class DumpTest(support.ModelTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.output = str(self.folder / "out.bin")
        self.part = Path(self.output + ".part")
        self.log = []
        self.original = support.dump(self.model)
        # settings changed since the old dump
        changed = bytearray(self.original)
        changed[SETTINGS : SETTINGS + 16] = random.Random(3).randbytes(16)
        self.changed = bytes(changed)

    def simulate(self, flash=None, fault=None, version=None):
        flash = self.original if flash is None else flash
        version = version or self.model.version
        return SimulatedMonitor(flash, version, on_flash_read=fault)

    def dump(self, flash=None, fault=None, version=None):
        simulated = self.simulate(flash, fault, version)
        monitor = Monitor(simulated, support.no_wait)
        try:
            return dump_usb.dump_flash(monitor, monitor.info(), self.output, self.log.append)
        finally:
            self.assertEqual(simulated.changed_addresses, [], "the flash was changed")
            self.assertFalse(simulated.flash_mode, "flash mode is still on")

    def assert_dump_fails(self, message, **options):
        with self.assertRaisesRegex(MonitorError, message):
            self.dump(**options)

    def assert_exact(self, result, expected):
        self.assertTrue(result == expected, "the data is wrong")
        self.assertTrue(Path(self.output).read_bytes() == expected, "the file is wrong")
        self.assertEqual(os.listdir(self.folder), ["out.bin"])

    def logged(self, text):
        return sum(text in line for line in self.log)

    # --- reading

    def test_full_dump(self):
        self.assert_exact(self.dump(self.changed), self.changed)
        self.assertTrue(self.logged("old dump: f10000-f1ffff"))
        self.assertEqual(os.stat(self.output).st_mode & 0o077, 0, "others can read the file")

    def test_without_an_old_dump_everything_is_read_twice(self):
        with mock.patch.object(dump_usb, "load_reference", return_value=None):
            result = self.dump(self.changed, once(0x123456, wrong_bit))
        self.assert_exact(result, self.changed)
        self.assertTrue(self.logged("two reads differ"))

    def test_glitches(self):
        randomness = random.Random(1)
        places = [randomness.randrange(len(self.original)) for _ in range(12)]
        places += [0, len(self.original) - 1, SETTINGS, SETTINGS]
        simulated = None

        def lose_flash_mode(data):
            simulated.lose_flash_mode()
            return b"\xff" * len(data)

        actions = (wrong_bit, i2c_error, lose_flash_mode)
        faults = [once(place, randomness.choice(actions)) for place in places]

        def fault(address, data):
            for single in faults:
                data = single(address, data)
            return data

        simulated = self.simulate(self.changed, fault)
        monitor = Monitor(simulated, support.no_wait)
        result = dump_usb.dump_flash(monitor, monitor.info(), self.output, self.log.append)
        self.assert_exact(result, self.changed)

    def test_flash_mode_lost_again_and_again(self):
        simulated = None
        count = 0

        def fault(address, data):
            nonlocal count
            if address % 0x100000 == 0x8000 - 0x8000 % 56:
                count += 1
                if count % 3:
                    simulated.lose_flash_mode()
                    return b"\xff" * len(data)
            return data

        simulated = self.simulate(fault=fault)
        monitor = Monitor(simulated, support.no_wait)
        result = dump_usb.dump_flash(monitor, monitor.info(), self.output, self.log.append)
        self.assert_exact(result, self.original)
        self.assertGreater(self.logged("left flash mode"), 3)

    def test_unstable_place_is_never_saved(self):
        randomness = random.Random(2)

        def fault(address, data):
            if 0xF20000 <= address < 0xF20038:
                return randomness.randbytes(1) + data[1:]
            return data

        self.assert_dump_fails("f20000 cannot be read reliably", fault=fault)
        self.assertEqual(self.part.stat().st_size, 0xF20000)
        self.assertFalse(os.path.exists(self.output))

    def test_damaged_program_is_reported(self):
        damaged = bytearray(self.original)
        damaged[0x060000] ^= 1
        self.assertIsNone(self.dump(bytes(damaged)))
        self.assertIn("A CHECK FAILED", self.log[-1])
        self.assertTrue(Path(self.output).read_bytes() == damaged)

    def test_patched_monitor(self):
        patched = support.patched_dump(self.model)
        self.assert_exact(self.dump(patched), patched)
        self.assertTrue(self.logged("bank B is selected"))

    # --- stopping and continuing

    def test_continue_after_ctrl_c_and_a_torn_block(self):
        with self.assertRaises(KeyboardInterrupt):
            self.dump(fault=once(0x345678, ctrl_c))
        self.assertEqual(self.part.stat().st_size, 0x340000)
        with self.part.open("ab") as file:
            file.write(b"x" * 1234)
        with self.assertRaises(KeyboardInterrupt):
            self.dump(fault=once(0x340010, ctrl_c))
        self.assertEqual(self.part.stat().st_size, 0x340000)
        self.log.clear()
        self.assert_exact(self.dump(), self.original)
        self.assertIn("continuing at 340000", self.log)

    def test_cable_pulled(self):
        pulled = False

        def fault(address, data):
            nonlocal pulled
            pulled = pulled or address >= 0x200000
            if pulled:
                raise MonitorError("USB send failed")
            return data

        self.assert_dump_fails("cannot be read reliably", fault=fault)
        self.assertEqual(self.part.stat().st_size, 0x200000)
        self.assert_exact(self.dump(), self.original)

    def test_nothing_answers_any_more(self):
        """Not even when flash mode is switched off."""
        simulated = self.simulate()
        monitor = Monitor(simulated, support.no_wait)
        info = monitor.info()
        simulated.die_after = simulated.transfers + 100000
        with self.assertRaisesRegex(MonitorError, "cannot be read reliably"):
            dump_usb.dump_flash(monitor, info, self.output, self.log.append)
        self.assertTrue(self.logged("could not leave flash mode"))
        self.assertIn(cli.POWER_CYCLE, self.log)
        self.assertGreater(self.part.stat().st_size, 0)
        self.assert_exact(self.dump(), self.original)

    def test_disk_full(self):
        little = SimpleNamespace(free=1 << 20)
        with mock.patch.object(dump_usb.shutil, "disk_usage", return_value=little):
            self.assert_dump_fails("not enough free disk space")
        full = OSError(errno.ENOSPC, "No space left on device")
        with mock.patch.object(os, "fsync", side_effect=[None, None, None, full]):
            with self.assertRaises(OSError):
                self.dump()
        self.assert_exact(self.dump(), self.original)

    # --- refusing

    def test_refuses_to_mix_or_overwrite(self):
        with self.assertRaises(KeyboardInterrupt):
            self.dump(fault=once(0x025000, ctrl_c))
        other = support.OTHER[self.model]
        self.assert_dump_fails(
            "unfinished file is from " + self.model.name,
            flash=support.dump(other),
            version=other.version,
        )
        test_version = (4, self.model.test_versions[0])
        self.assert_dump_fails("unfinished file is from", version=test_version)
        self.assertEqual(self.part.stat().st_size, 0x020000)

        damaged = bytearray(self.part.read_bytes())
        damaged[-5] ^= 1
        self.part.write_bytes(damaged)
        self.assert_dump_fails("differs from the monitor")

        info_file = Path(str(self.part) + ".json")
        info_file.unlink()
        self.assert_dump_fails("has no valid")
        info_file.write_text("{")
        self.assert_dump_fails("has no valid")

        source = {
            "model": self.model.name,
            "version": list(self.model.version),
            "spare_bank": BANK_B,
        }
        info_file.write_text(json.dumps(source))
        with self.part.open("r+b") as file:
            fcntl.flock(file, fcntl.LOCK_EX)
            self.assert_dump_fails("another run")

        Path(self.output).write_text("mine")
        self.assert_dump_fails("exists already")
        self.assertEqual(Path(self.output).read_text(), "mine")


@support.needs_dumps
class CheckDumpTest(unittest.TestCase):
    def check(self, dump):
        return dump_usb.check_dump(bytes(dump), support.silent)

    def test_good_dumps(self):
        for model in MODELS.values():
            self.assertTrue(self.check(support.dump(model)))
            self.assertTrue(self.check(support.patched_dump(model)))

    def test_empty_bank_selected(self):
        dump = bytearray(support.dump(support.M95R))
        dump[0x010000] = 1
        self.assertFalse(self.check(dump))

    def test_damaged_or_short(self):
        dump = bytearray(support.dump(support.M950))
        self.assertFalse(self.check(dump[:-1]))
        self.assertFalse(self.check(b""))
        dump[0x070000] ^= 1
        self.assertFalse(self.check(dump))


class ChooseDeviceTest(unittest.TestCase):
    P950 = support.M950.usb_product_id
    P95R = support.M95R.usb_product_id

    def test_choice(self):
        self.assertEqual(choose_device([self.P950]), 0)
        self.assertEqual(choose_device([self.P95R, self.P950], "27GP950"), 1)
        self.assertEqual(choose_device([self.P95R, self.P950], "27GP95R"), 0)

    def test_refusals(self):
        for product_ids, name, message in (
            ([self.P95R, self.P950], None, "say which model"),
            ([self.P95R, self.P95R], "27GP95R", "unplug one"),
            ([self.P95R], "27GP950", "connected: 27GP95R"),
            ([], None, "none"),
        ):
            with self.assertRaisesRegex(MonitorError, message):
                choose_device(product_ids, name)


class CommandLineTest(unittest.TestCase):
    def test_arguments(self):
        parse = dump_usb.parse_arguments
        self.assertEqual(parse(["a.bin"]), ("read", None, "a.bin", True))
        self.assertEqual(parse(["a.bin", "--yes"]), ("read", None, "a.bin", False))
        self.assertEqual(parse(["27gp950", "a.bin"]), ("read", "27GP950", "a.bin", True))
        self.assertEqual(parse(["check", "a.bin"]), ("check", None, "a.bin", True))
        for wrong in ([], ["27GP950"], ["check"], ["27GP999", "a.bin"], ["-x"], ["a", "b", "c"]):
            self.assertIsNone(parse(wrong), wrong)

    @support.needs_dumps
    def test_wrong_model_named(self):
        simulated = SimulatedMonitor(support.dump(support.M950), support.M950.version)
        with mock.patch.object(dump_usb, "UsbBridge", return_value=simulated):
            with mock.patch("builtins.print"):
                self.assertEqual(dump_usb.connect("27GP950")[1].model, support.M950)
                with self.assertRaisesRegex(MonitorError, "says it is a 27GP950"):
                    dump_usb.connect("27GP95R")


if __name__ == "__main__":
    unittest.main()
