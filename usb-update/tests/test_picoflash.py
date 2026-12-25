"""picoflash.py and pf.py together, on a simulated RP2040 and flash chip."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import picoflash
from lgmonitor.flash_access import BANK_B, BANK_B_END, BOOT_BYTE
from lgmonitor.image import HEADER
from lgmonitor.package_builder import standard_package
from pico_link import PicoError

from . import support
from .simulated_pico import SimulatedChip, SimulatedLink

MODEL = support.M95R
FREQUENCY = 4000000


class PicoTestCase(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(picoflash, "show", support.silent)
        patcher.start()
        self.addCleanup(patcher.stop)

    def connect(self, contents, busy=False, **options):
        self.chip = SimulatedChip(contents, **options)
        self.link = SimulatedLink(self.chip, busy)
        self.addCleanup(self.link.close)
        return self.link

    def arguments(self, **options):
        return SimpleNamespace(hz=FREQUENCY, start=None, length=None, **options)


@support.needs_dumps
class FlashPackageTest(PicoTestCase):
    def flash(self, contents, model=MODEL, **options):
        self.before = bytes(contents)
        link = self.connect(contents, **options)
        picoflash.flash_package(link, standard_package(model), FREQUENCY, support.silent)

    def assert_nothing_written(self, message, contents, **options):
        with self.assertRaisesRegex(PicoError, message):
            self.flash(contents, **options)
        self.assertEqual(self.chip.erased, [])
        self.assertTrue(self.chip.contents == self.before)

    def assert_only_bank_b_and_boot_byte_changed(self):
        after = self.chip.contents
        self.assertTrue(after[:BOOT_BYTE] == self.before[:BOOT_BYTE])
        self.assertTrue(after[HEADER:BANK_B] == self.before[HEADER:BANK_B])
        self.assertTrue(after[BANK_B_END:] == self.before[BANK_B_END:])

    def test_original_monitor(self):
        self.flash(support.dump(MODEL))
        image = support.package(MODEL).image
        self.assertTrue(self.chip.contents[BANK_B:BANK_B_END] == image[0x010000:0x1B0000])
        self.assertEqual(self.chip.contents[BOOT_BYTE], 1)
        self.assertEqual(self.chip.erased[-1], BOOT_BYTE)
        self.assertEqual(self.chip.erased.count(BOOT_BYTE), 1)
        self.assert_only_bank_b_and_boot_byte_changed()

    def test_patched_monitor_selects_bank_a_first(self):
        self.flash(support.patched_dump(MODEL, with_light_command=False))
        image = support.package(MODEL).image
        self.assertTrue(self.chip.contents[BANK_B:BANK_B_END] == image[0x010000:0x1B0000])
        self.assertEqual((self.chip.erased[0], self.chip.erased[-1]), (BOOT_BYTE, BOOT_BYTE))
        self.assertLess(len(self.chip.erased), 28, "only changed blocks shall be written")
        self.assert_only_bank_b_and_boot_byte_changed()

    def test_interrupted(self):
        link = self.connect(support.patched_dump(MODEL, with_light_command=False))
        self.before = bytes(self.chip.contents)
        real_erase, count = link.erase, []

        def erase(address, size):
            count.append(address)
            if len(count) == 5:
                raise PicoError("cable pulled")
            real_erase(address, size)

        with mock.patch.object(link, "erase", erase), self.assertRaisesRegex(PicoError, "pulled"):
            picoflash.flash_package(link, standard_package(MODEL), FREQUENCY, support.silent)
        self.assertEqual(self.chip.contents[BOOT_BYTE], 0, "the original must be selected")
        self.assert_only_bank_b_and_boot_byte_changed()

    def test_refusals(self):
        original = support.dump(MODEL)
        self.assert_nothing_written("CPU still uses the flash", original, busy=True)
        self.assert_nothing_written("only for the 27GP95R", original, model=support.M950)
        self.assert_nothing_written("write protection", original, status=(0x7C, 0x00, 0x40))
        damaged = bytearray(original)
        damaged[0x050000] ^= 1
        self.assert_nothing_written("bank A is not the original", damaged)
        odd = bytearray(original)
        odd[BOOT_BYTE] = 0x55
        self.assert_nothing_written("unexpected boot byte 55", odd)


@support.needs_dumps
class CommandTest(PicoTestCase):
    def test_boot_a(self):
        patched = support.patched_dump(MODEL)
        link = self.connect(patched)
        with self.assertRaisesRegex(PicoError, "add --yes-write"):
            picoflash.command_boot_a(link, self.arguments(yes_write=False))
        self.assertEqual(self.chip.erased, [])
        picoflash.command_boot_a(link, self.arguments(yes_write=True))
        self.assertEqual(self.chip.erased, [BOOT_BYTE])
        self.assertTrue(self.chip.contents[:BANK_B] == support.dump(MODEL)[:BANK_B])
        self.assertTrue(self.chip.contents[BANK_B:] == patched[BANK_B:])

    def test_read_and_write(self):
        original = support.dump(MODEL)
        changed = bytearray(original)
        changed[0x234567] ^= 0xFF
        changed[0xFFFFFF] ^= 0xFF
        link = self.connect(original, status=(0x00, 0x00, 0x40))
        with tempfile.TemporaryDirectory() as folder:
            new, copy = Path(folder, "new.bin"), Path(folder, "copy.bin")
            new.write_bytes(changed)
            self.chip.status[0x05] = 0x8C  # the settings are protected, and this would write them
            with self.assertRaisesRegex(PicoError, "write protection"):
                picoflash.command_write(link, self.arguments(file=str(new), yes_write=True))
            self.chip.status[0x05] = 0x00
            picoflash.command_write(link, self.arguments(file=str(new), yes_write=True))
            self.assertEqual(self.chip.erased, [0x230000, 0xFF0000])
            picoflash.command_read(link, self.arguments(file=str(copy)))
            self.assertTrue(copy.read_bytes() == changed)


class WiresTest(PicoTestCase):
    def test_drives_nothing(self):
        link = self.connect(b"")
        link.hardware.log.clear()
        states = link.wire_states()
        self.assertEqual(states, bytes([0, 1, 0]) * 6)
        self.assertEqual({entry[2] for entry in link.hardware.log}, {"in"})


if __name__ == "__main__":
    unittest.main()
