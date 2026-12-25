"""patch.py from the first patch to going back, on a simulated monitor."""

import unittest

import patch
from lgmonitor.errors import MonitorError
from lgmonitor.flash_access import BANK_B, BANK_B_END, BOOT_BYTE
from lgmonitor.image import HEADER
from lgmonitor.monitor import Monitor

from . import support
from .simulated_flash import SimulatedMonitor


@support.for_each_model
class PatchTest(support.ModelTestCase):
    def setUp(self):
        self.original = support.dump(self.model)
        self.connect(self.original)

    def connect(self, flash):
        """Also stands for unplugging the power cable."""
        self.simulated = SimulatedMonitor(flash, self.model.version)
        self.monitor = Monitor(self.simulated, support.no_wait)

    def run_action(self, action, answer=None, **options):
        answer = answer or self.model.name.lower()
        info = self.monitor.info()
        action(self.monitor, info, ask=lambda _question: answer, log=support.silent, **options)
        flash = self.simulated.flash
        self.assertTrue(flash[:BOOT_BYTE] == self.original[:BOOT_BYTE])
        self.assertTrue(flash[HEADER:BANK_B] == self.original[HEADER:BANK_B])
        self.assertTrue(flash[BANK_B_END:] == self.original[BANK_B_END:])

    def assert_patched(self, with_light_command):
        image = support.package(self.model, with_light_command).image
        flash = self.simulated.flash
        self.assertTrue(flash[BANK_B:BANK_B_END] == image[0x010000:0x1B0000])
        self.assertEqual(flash[BOOT_BYTE], self.original[BOOT_BYTE] | 1)

    def test_not_confirmed(self):
        with self.assertRaisesRegex(MonitorError, "nothing was changed"):
            self.run_action(patch.patch, answer="no")
        self.assertEqual(self.simulated.changed_addresses, [])

    def test_restore_without_a_patch_does_nothing(self):
        self.run_action(patch.restore)
        self.assertEqual(self.simulated.changed_addresses, [])

    def test_patch_patch_again_and_restore(self):
        self.run_action(patch.patch)
        self.assert_patched(with_light_command=True)
        self.connect(self.simulated.flash)
        self.run_action(patch.patch, with_light_command=False)
        self.assert_patched(with_light_command=False)
        self.connect(self.simulated.flash)
        self.run_action(patch.restore)
        self.assertEqual(self.simulated.flash[BOOT_BYTE], self.original[BOOT_BYTE])


if __name__ == "__main__":
    unittest.main()
