"""Writing bank B and selecting a bank, on a simulated monitor."""

import struct
import unittest
from unittest import mock

from lgmonitor import flashing
from lgmonitor.errors import MonitorError
from lgmonitor.flash_access import BANK_B, BANK_B_END, BOOT_BYTE, FlashAccess
from lgmonitor.image import HEADER, Header, check_image, crc32
from lgmonitor.monitor import Monitor

from . import support
from .simulated_flash import SimulatedMonitor

BANK_A_IMAGE = slice(0x010000, 0x1B0000)  # the image is made for bank A; bank B gets the same


def write(simulated, package, rewrite=False):
    """Like the tools do it. Returns the boot byte."""
    monitor = Monitor(simulated, support.no_wait)
    boot_byte = flashing.boot_byte_for(monitor.info(), package, rewrite)
    action = flashing.rewrite_bank_b if rewrite else flashing.write_bank_b
    with FlashAccess(simulated, support.no_wait) as flash:
        action(flash, package.image, boot_byte, support.silent)
    return boot_byte


class FlashingTestCase(support.ModelTestCase):
    def assert_only_bank_b_and_boot_byte_changed(self, before, after):
        self.assertTrue(after[:BOOT_BYTE] == before[:BOOT_BYTE], "start of the flash changed")
        self.assertTrue(after[HEADER:BANK_B] == before[HEADER:BANK_B], "bank A changed")
        self.assertTrue(after[BANK_B_END:] == before[BANK_B_END:], "end of the flash changed")


@support.for_each_model
class WriteTest(FlashingTestCase):
    def test_writes_bank_b_and_selects_it_last(self):
        before, package = support.dump(self.model), support.package(self.model)
        monitor = SimulatedMonitor(before, self.model.version)
        boot_byte = write(monitor, package)
        self.assertEqual(boot_byte, before[BOOT_BYTE] | 1)
        self.assertEqual(monitor.flash[BOOT_BYTE], boot_byte)
        self.assertTrue(monitor.flash[BANK_B:BANK_B_END] == package.image[BANK_A_IMAGE])
        self.assert_only_bank_b_and_boot_byte_changed(before, monitor.flash)
        # erased and programmed once, after everything else
        self.assertEqual(monitor.changed_addresses[-2:], [BOOT_BYTE] * 2)
        self.assertEqual(monitor.changed_addresses.count(BOOT_BYTE), 2)


@support.for_each_model
class RewriteTest(FlashingTestCase):
    def test_selects_bank_a_first_and_bank_b_last(self):
        before = support.patched_dump(self.model, with_light_command=False)
        package = support.package(self.model)
        monitor = SimulatedMonitor(before, self.model.version)
        write(monitor, package, rewrite=True)
        self.assertEqual(monitor.flash[BOOT_BYTE], before[BOOT_BYTE])
        self.assertTrue(monitor.flash[BANK_B:BANK_B_END] == package.image[BANK_A_IMAGE])
        self.assert_only_bank_b_and_boot_byte_changed(before, monitor.flash)
        self.assertEqual(monitor.changed_addresses[:2], [BOOT_BYTE] * 2)
        self.assertEqual(monitor.changed_addresses[-2:], [BOOT_BYTE] * 2)
        self.assertEqual(monitor.changed_addresses.count(BOOT_BYTE), 4)


@support.needs_dumps
class RewriteInterruptedTest(FlashingTestCase):
    def test_never_leaves_an_unfinished_bank_b_selected(self):
        before = support.patched_dump(support.M95R, with_light_command=False)
        package = support.package(support.M95R)
        seen = set()
        for transfers in (2000, 60000, 100000, 130000, 160000, 200000):
            with self.subTest(transfers=transfers):
                monitor = SimulatedMonitor(before, support.M95R.version, die_after=transfers)
                with self.assertRaisesRegex(MonitorError, "cable pulled"):
                    write(monitor, package, rewrite=True)
                self.assert_only_bank_b_and_boot_byte_changed(before, monitor.flash)
                changed = monitor.flash[BANK_B:BANK_B_END] != before[BANK_B:BANK_B_END]
                if changed:
                    self.assertEqual(monitor.flash[BOOT_BYTE] & 1, 0)
                seen.add(changed)
        self.assertEqual(seen, {False, True}, "the test must cover both cases")

    def test_damaged_bank_a_stops_it(self):
        before = bytearray(support.patched_dump(support.M95R))
        before[0x090000] ^= 1
        monitor = SimulatedMonitor(before, support.M95R.version)
        with self.assertRaisesRegex(MonitorError, "checksum is wrong"):
            write(monitor, support.package(support.M95R), rewrite=True)
        self.assertEqual(monitor.changed_addresses, [])


@support.needs_dumps
class WriteFailureTest(unittest.TestCase):
    def write_and_fail(self, message, **faults):
        before = support.dump(support.M95R)
        monitor = SimulatedMonitor(before, support.M95R.version, **faults)
        with self.assertRaisesRegex(MonitorError, message):
            write(monitor, support.package(support.M95R))
        self.assertTrue(monitor.flash[:BANK_B] == before[:BANK_B], "more than bank B changed")

    def test_interrupted(self):
        for transfers in (5, 40, 3000, 60000):
            with self.subTest(transfers=transfers):
                self.write_and_fail("cable pulled", die_after=transfers)

    def test_page_that_cannot_be_written(self):
        self.write_and_fail("cannot be verified", bad_page=0x800100)

    def test_video_chip_not_opened(self):
        with mock.patch.object(FlashAccess, "_open_video_chip"):
            self.write_and_fail("error 4 from 49")


@support.for_each_model
class SelectOriginalTest(FlashingTestCase):
    def select(self, flash):
        monitor = SimulatedMonitor(flash, self.model.version)
        with FlashAccess(monitor, support.no_wait) as access:
            flashing.select_original(access, support.silent)
        return monitor.flash

    def test_changes_only_the_boot_byte(self):
        before = support.patched_dump(self.model)
        after = self.select(before)
        self.assertEqual(after[BOOT_BYTE], before[BOOT_BYTE] & 0xF0)
        self.assertTrue(after[BANK_B:] == before[BANK_B:])
        self.assert_only_bank_b_and_boot_byte_changed(before, after)

    def test_refuses_when_bank_a_runs(self):
        with self.assertRaisesRegex(MonitorError, "bank B is not active"):
            self.select(support.dump(self.model))


@support.needs_dumps
class RefusalTest(unittest.TestCase):
    def boot_byte_for(self, flash, model, package, rewrite=False):
        info = Monitor(SimulatedMonitor(flash, model.version), support.no_wait).info()
        return flashing.boot_byte_for(info, package, rewrite)

    def test_wrong_model(self):
        for model, other in support.OTHER.items():
            with self.assertRaisesRegex(MonitorError, "package is for"):
                self.boot_byte_for(support.dump(model), model, support.package(other))

    def test_wrong_bank(self):
        model = support.M95R
        package = support.package(model)
        with self.assertRaisesRegex(MonitorError, "not the spare bank"):
            self.boot_byte_for(support.patched_dump(model), model, package)
        with self.assertRaisesRegex(MonitorError, "not the active bank"):
            self.boot_byte_for(support.dump(model), model, package, rewrite=True)

    def test_writes_outside_bank_b(self):
        monitor = SimulatedMonitor(support.dump(support.M95R), support.M95R.version)
        with FlashAccess(monitor, support.no_wait) as flash:
            for address in (0x000000, 0x010000, 0x7F0000, 0x9A0000, 0xFF0000):
                with self.assertRaises(ValueError):
                    flash.erase_block(address)
                with self.assertRaises(ValueError):
                    flash.program_page(address, bytes(256))
        self.assertEqual(monitor.changed_addresses, [])


@support.needs_dumps
class ImageCheckTest(unittest.TestCase):
    """An image with a wrong unpacked size once stopped a real monitor from starting."""

    def test_wrong_size_for_the_boot_loader(self):
        model = support.M95R
        image = bytearray(support.package(model).image[:-4])
        header = Header.parse(image[HEADER:])
        size = struct.unpack_from("<I", image, header.program_end - 6)[0]
        struct.pack_into("<I", image, header.program_end - 6, size + 1)
        # all checksums are right again, only the size is wrong
        program = image[header.program_start : header.program_end]
        struct.pack_into("<I", image, HEADER + 5 * 4, crc32(program))
        image += crc32(image).to_bytes(4, "big")
        with self.assertRaisesRegex(MonitorError, "could not unpack"):
            check_image(bytes(image), model)

    def test_damaged_image(self):
        image = bytearray(support.package(support.M950).image)
        image[0x100000] ^= 1
        with self.assertRaisesRegex(MonitorError, "checksum"):
            check_image(bytes(image), support.M950)

    def test_other_model(self):
        with self.assertRaisesRegex(MonitorError, "not for the 27GP95R"):
            check_image(support.package(support.M950).image, support.M95R)


if __name__ == "__main__":
    unittest.main()
