"""LG's original firmware, which every patch starts from: from an LG package or from a dump."""

import hashlib
from pathlib import Path

from .errors import MonitorError
from .image import BANK_END, HEADER, check_image, crc32, load_package
from .paths import PACKAGE_FOLDER, find_dump

FLASH_SIZE = 0x1000000
BANK_START = 0x10000
RESOURCE_SIZE = 0x584ED8


def image_from_dump(dump, model) -> bytes:
    """The image an update from LG would contain.

    Works with the dump of a patched monitor too, because the original is still in bank A.
    """
    if len(dump) != FLASH_SIZE:
        raise MonitorError("the dump must have 16 MB, this one has %d bytes" % len(dump))
    program = dump[HEADER:BANK_END]
    if hashlib.sha256(program).hexdigest() != model.program_sha256:
        raise MonitorError(
            "bank A in the dump is not the firmware %s of the %s. The patch was made for exactly "
            "that version and must be updated for any other one" % (model.version_text, model.name)
        )
    boot_sector = bytes(HEADER - BANK_START)
    resources = dump[model.resource_offset : model.resource_offset + RESOURCE_SIZE]
    image = dump[:BANK_START] + boot_sector + program + resources
    return image + crc32(image).to_bytes(4, "big")


def find_original(model) -> tuple[bytes, Path | None]:
    """Returns the image, and LG's package if it came from there."""
    packages = list(PACKAGE_FOLDER.glob("MODEL_%s_*STOCK*.zip" % model.name))
    if len(packages) > 1:
        raise MonitorError("more than one STOCK package for the " + model.name)
    if packages:
        return load_package(packages[0]).image, packages[0]
    path = find_dump(model)
    if not path:
        raise MonitorError(
            "the original firmware is missing. First dump it from your monitor:\n"
            "  python3 dump_usb.py %s ../fw/%s.bin" % (model.name, model.name.lower())
        )
    image = image_from_dump(path.read_bytes(), model)
    check_image(image, model)
    return image, None
