"""unpack.js and pack.js at the top of the repository."""

import subprocess
import tempfile
import unittest
from pathlib import Path

from lgmonitor.paths import REPOSITORY, find_dump

from . import support


@support.for_each_model
class UnpackPackTest(support.ModelTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.source = find_dump(self.model)
        result = self.run_tool("unpack.js", "-o", self.folder / "unpacked", self.source)
        self.assertEqual(result.returncode, 0, result.stderr)
        (self.unpacked,) = (self.folder / "unpacked").iterdir()

    def run_tool(self, name, *arguments):
        command = ["node", REPOSITORY / name, *arguments]
        return subprocess.run([str(part) for part in command], capture_output=True, text=True)

    def pack(self):
        output = self.folder / "packed"
        result = self.run_tool("pack.js", "-o", output, "--base", self.source, self.unpacked)
        return result, [path.read_bytes() for path in output.glob("*.bin")]

    def find(self, pattern):
        return sorted(self.unpacked.rglob(pattern))[0]

    def test_unedited(self):
        _, (packed,) = self.pack()
        self.assertTrue(packed == support.dump(self.model))

    def test_edited_program_and_image(self):
        program_file = self.find("main_app.bin")
        program = bytearray(program_file.read_bytes())
        program[self.model.brightness_curves] ^= 1
        program_file.write_bytes(program)
        # replace a picture by another one of the same size
        pictures = self.find("081c_*") / "000_200x200.png", self.find("081c_*") / "005_200x200.png"
        pictures[0].write_bytes(pictures[1].read_bytes())
        result, (packed,) = self.pack()
        self.assertIn("2 change(s)", result.stdout)
        self.assertIn("verified", result.stdout)

        edited = self.folder / "edited.bin"
        edited.write_bytes(packed)
        self.run_tool("unpack.js", "-o", self.folder / "again", edited)
        programs = [path.read_bytes() for path in (self.folder / "again").rglob("main_app.bin")]
        self.assertIn(bytes(program), programs)

    def test_wrong_size(self):
        with self.find("regions/ffc000*.bin").open("ab") as file:
            file.write(b"x")
        result, packed = self.pack()
        self.assertEqual((result.returncode, packed), (1, []))
        self.assertIn("must stay", result.stderr)


if __name__ == "__main__":
    unittest.main()
