"""Building the patch from a dump, as somebody without LG's packages does it."""

import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lgmonitor import original_firmware, package_builder, paths
from lgmonitor.errors import MonitorError
from lgmonitor.image import load_package

from . import support


@support.for_each_model
class BuildFromDumpTest(support.ModelTestCase):
    def setUp(self):
        # read everything before the folders are replaced
        self.dump = support.dump(self.model)
        self.other_dump = support.dump(support.OTHER[self.model])
        self.patched_dump = support.patched_dump(self.model)
        self.package = support.package(self.model)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        for module, name in (
            (paths, "DUMP_FOLDER"),
            (original_firmware, "PACKAGE_FOLDER"),
            (package_builder, "PACKAGE_FOLDER"),
        ):
            patcher = mock.patch.object(module, name, self.folder)
            patcher.start()
            self.addCleanup(patcher.stop)

    def build(self, dump=None):
        if dump:
            (self.folder / (self.model.name.lower() + ".bin")).write_bytes(dump)
        with contextlib.redirect_stdout(io.StringIO()):
            return load_package(package_builder.standard_package(self.model))

    def test_same_firmware_as_from_the_usual_source(self):
        # the dump of a patched monitor: the original is still in bank A
        self.assertEqual(self.build(self.patched_dump), self.package)

    def test_without_a_dump(self):
        with self.assertRaisesRegex(MonitorError, "First dump it"):
            self.build()

    def test_other_firmware_version(self):
        dump = bytearray(self.dump)
        dump[0x020000] ^= 1
        with self.assertRaisesRegex(MonitorError, "must be updated"):
            self.build(dump)

    def test_dump_of_the_other_model(self):
        with self.assertRaisesRegex(MonitorError, "must be updated"):
            self.build(self.other_dump)

    def test_incomplete_dump(self):
        with self.assertRaisesRegex(MonitorError, "16 MB"):
            self.build(self.dump[:-1])


if __name__ == "__main__":
    unittest.main()
