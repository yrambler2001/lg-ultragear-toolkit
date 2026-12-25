"""Writing firmware to bank B and choosing the bank the monitor starts from.

The original firmware in bank A is never written. The boot byte is changed only after everything
else was verified, so an interruption leaves the original firmware selected.
"""

from .errors import MonitorError
from .flash_access import BANK_A, BANK_B, BANK_BLOCKS, BLOCK, BOOT_BYTE, PAGE
from .image import BANK_END, HEADER, HEADER_SIZE, PACKED_PROGRAM, Header, crc32
from .monitor import BANK_A as SPARE_A
from .monitor import BANK_B as SPARE_B

PROGRAM_START = 0x31080
EMPTY_PAGE = b"\xff" * PAGE


def boot_byte_for(info, package, rewrite=False) -> int:
    """Checks that the package fits the monitor; returns the boot byte that selects bank B.

    rewrite: bank B is running already and will be replaced.
    """
    if info.model != package.model:
        name = info.model.name if info.model else None
        raise MonitorError("package is for %s, monitor is %s" % (package.model.name, name))
    if not info.resource_version == package.resource_version == info.model.resource_version:
        raise MonitorError("resource version differs")
    if rewrite and info.spare_bank != SPARE_A:
        raise MonitorError("bank B is not the active bank; use write")
    if not rewrite and info.spare_bank != SPARE_B:
        raise MonitorError("bank B is not the spare bank; updating bank A is not safe")
    return 0x11 if info.spare_resources == 1 else 0x01


def set_boot_byte(flash, old, new, log):
    for _ in range(5):
        flash.write_boot_byte(new)
        if flash.read_confirmed(BOOT_BYTE, 1)[0] == new:
            log("boot byte %02x -> %02x" % (old, new))
            return
    raise MonitorError("BOOT BYTE NOT CONFIRMED. Do not switch the monitor off")


def _write_block(flash, address, data, log):
    for _ in range(3):
        flash.erase_block(address)
        for offset in range(0, BLOCK, PAGE):
            page = data[offset : offset + PAGE]
            if page != EMPTY_PAGE:
                flash.program_page(address + offset, page)
        if flash.read_range(address, BLOCK) == data:
            return
        log("block %06x differs, trying again" % address)
    raise MonitorError(
        "block %06x cannot be verified; boot byte NOT changed, the old firmware stays active"
        % address
    )


def write_bank_b(flash, image, boot_byte, log=print):
    """Bank A must be selected. Writes bank B, verifies it, then selects it."""
    old = flash.read_confirmed(BOOT_BYTE, 1)[0]
    if old & 0x0F:
        raise MonitorError("boot byte is %02x, bank A is not the active bank" % old)
    if old & 0x10 != boot_byte & 0x10:
        raise MonitorError("boot byte %02x does not match the resource bank" % old)
    if flash.read_confirmed(HEADER, 32) == image[HEADER : HEADER + 32]:
        log("note: bank A already holds this same firmware")
    flash.unprotect()
    for number in range(BANK_BLOCKS):
        source = BANK_A + number * BLOCK
        address = BANK_B + number * BLOCK
        _write_block(flash, address, image[source : source + BLOCK], log)
        log("block %2d/%d  %06x  written and verified" % (number + 1, BANK_BLOCKS, address))
    set_boot_byte(flash, old, boot_byte, log)


def select_original(flash, log=print):
    """Bank B is running: check the original firmware in bank A, then select it."""
    old = flash.read_confirmed(BOOT_BYTE, 1)[0]
    if old not in (0x01, 0x11):
        raise MonitorError("boot byte is %02x, bank B is not active" % old)
    header = Header.parse(flash.read_confirmed(HEADER, HEADER_SIZE))
    log("checking the old program in bank A (about 4 minutes)")
    if header.program_start != PROGRAM_START or not PACKED_PROGRAM < header.program_end < BANK_END:
        raise MonitorError("bank A has no valid header")
    size = header.program_end - header.program_start
    if crc32(flash.read_range(header.program_start, size)) != header.program_crc:
        raise MonitorError("bank A program checksum is wrong; nothing changed")
    log("bank A checksum OK")
    set_boot_byte(flash, old, old & 0xF0, log)


def rewrite_bank_b(flash, image, boot_byte, log=print):
    """Bank B is running: select the checked bank A first, then write bank B and select it again."""
    old = flash.read_confirmed(BOOT_BYTE, 1)[0]
    if old != boot_byte:
        raise MonitorError("boot byte is %02x, expected %02x" % (old, boot_byte))
    select_original(flash, log)
    write_bank_b(flash, image, boot_byte, log)
