#!/usr/bin/env python3
"""Read and write the monitor's 16 MB flash chip through an RP2040.

  python3 picoflash.py install                 copy the program to the RP2040 (needs MicroPython)
  python3 picoflash.py wires                   is each wire connected, stuck or busy? drives nothing
  python3 picoflash.py id                      chip ID and status, 20 times
  python3 picoflash.py read OUT [START LENGTH] read twice and compare (hex numbers)
  python3 picoflash.py boot-a --yes-write      select the original firmware in bank A (27GP95R),
                                               changes one 4 KB sector
  python3 picoflash.py write FILE [START LENGTH] --yes-write
                                               write only the 64 KB blocks that differ, then verify
  python3 picoflash.py flash PACKAGE.zip --yes-write
                                               27GP95R: write a package to bank B and select it.
      First unplug the monitor's power, start this, plug the power in, wait 10 seconds, then create
      a file named "go" in this folder.

Wires: flash pin 1 CS=GP17, 2 DO=GP16, 3 WP=GP20, 4 GND, 5 DI=GP19, 6 CLK=GP18, 7 HOLD=GP21.
Nothing is driven on them while no command runs.
"""

import argparse
import os
import sys
import time
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "usb-update"))

from lgmonitor.errors import MonitorError  # noqa: E402
from lgmonitor.flash_access import BANK_B, BLOCK, BOOT_BYTE  # noqa: E402
from lgmonitor.image import BANK_END, HEADER, load_package  # noqa: E402
from lgmonitor.models import MODELS  # noqa: E402
from lgmonitor.original_firmware import FLASH_SIZE  # noqa: E402
from lgmonitor.paths import find_dump  # noqa: E402
from pico_link import PicoError, PicoLink  # noqa: E402

MODEL = MODELS["27GP95R"]
CHIP_ID = "c84018"
SECTOR = 0x1000
PROGRAM_CHUNK = 0x1000
BANK_SIZE = BANK_END - BOOT_BYTE
PROGRAM_SIZE = BANK_END - HEADER

GO_FILE = HERE / "go"
GO_TIMEOUT = 25 * 60
DEVICE_FILES = ("pf.py", "main.py")
DEFAULT_FREQUENCY = 1000000

CMD_READ_ID = b"\x9f"
CMDS_READ_STATUS = (b"\x05", b"\x35", b"\x15")
STATUS_1_PROTECTION = 0x7C
STATUS_2_PROTECTION = 0x40
# only f00000-ffffff (settings, keys) protected; the monitor's firmware sets this
SETTINGS_PROTECTED = 0x0C

WIRE_NAMES = ("DO GP16", "CS GP17", "CLK GP18", "DI GP19", "WP GP20", "HOLD GP21")
# read with a pull-down and with a pull-up
WIRE_STATES = {(0, 1): "free (not held by anything)", (0, 0): "held LOW", (1, 1): "held HIGH"}


def show(*texts):
    print(*texts, flush=True)


# --- reading


def read_ids(pico, times=20):
    ids = [pico.command(CMD_READ_ID, 3).hex() for _ in range(times)]
    status = [pico.command(command, 1)[0] for command in CMDS_READ_STATUS]
    return ids, status


def format_status(status):
    return " ".join("%02x" % value for value in status)


def require_chip(pico):
    """Returns the three status registers."""
    ids, status = read_ids(pico)
    if set(ids) != {CHIP_ID}:
        raise PicoError("expected chip %s, got %s" % (CHIP_ID, sorted(set(ids))))
    return status


def read_once(pico, address, length):
    start = time.time()
    data = pico.read_flash(address, length)
    show("read %06x-%06x in %.0f s" % (address, address + length, time.time() - start))
    return data


def read_twice(pico, address, length):
    first, second = read_once(pico, address, length), read_once(pico, address, length)
    if first != second:
        different = sum(a != b for a, b in zip(first, second, strict=True))
        raise PicoError("two reads differ in %d bytes: lower --hz or check the wires" % different)
    return first


# --- writing


def write_and_verify(pico, address, data):
    """Erase and program one sector (4 KB) or block (64 KB)."""
    size = len(data)
    for _ in range(3):
        pico.erase(address, size)
        for offset in range(0, size, PROGRAM_CHUNK):
            chunk = data[offset : offset + PROGRAM_CHUNK]
            if chunk != b"\xff" * PROGRAM_CHUNK:
                pico.program(address + offset, chunk)
        if pico.read_flash(address, size) == data:
            return
    raise PicoError("%06x cannot be verified" % address)


def write_changed_blocks(pico, address, old, new):
    for offset in range(0, len(new), BLOCK):
        block = new[offset : offset + BLOCK]
        if old[offset : offset + BLOCK] != block:
            write_and_verify(pico, address + offset, block)
            show("%06x written and verified" % (address + offset))


def require_unprotected(status, settings_may_be_protected):
    protection = status[0] & STATUS_1_PROTECTION, status[1] & STATUS_2_PROTECTION
    allowed = [(0, 0)]
    if settings_may_be_protected:
        allowed.append((SETTINGS_PROTECTED, 0))
    if protection not in allowed:
        raise PicoError(
            "unexpected write protection (status %s); nothing written" % format_status(status)
        )


def load_original_dump():
    path = find_dump(MODEL)
    if not path:
        raise PicoError("the dump of the original %s is missing in ../fw" % MODEL.name)
    return path.read_bytes()


def require_original_bank_a(pico, original, message):
    if read_twice(pico, HEADER, PROGRAM_SIZE) != original[HEADER:BANK_END]:
        raise PicoError(message)


def wait_for_go(pico):
    """Keeps the monitor's CPU away from the flash until the file "go" exists."""
    deadline = time.time() + GO_TIMEOUT
    while not GO_FILE.exists():
        if time.time() > deadline:
            raise PicoError('no "go" for 25 minutes; nothing written')
        pico.hold_low()
        time.sleep(1)
    GO_FILE.unlink()


def flash_package(pico, package_path, frequency, wait):
    """Writes bank B while bank A is selected; selects bank B only after everything matches."""
    package = load_package(package_path)  # also checks what the boot loader will read
    if package.model != MODEL:
        raise PicoError("only for the " + MODEL.name)
    original = load_original_dump()
    original_boot_sector = original[BOOT_BYTE:HEADER]
    show("package checked:", os.path.basename(package_path))

    pico.hold_low()
    show("HOLD is low. Plug the monitor in now.")
    wait(pico)
    pico.detach()
    busy = pico.busy_windows(5000)
    if busy:
        raise PicoError(
            "the CPU still uses the flash (%d active windows in 5 s); nothing written" % busy
        )
    show("lines are quiet")

    pico.attach(frequency)
    require_unprotected(require_chip(pico), settings_may_be_protected=True)
    require_original_bank_a(pico, original, "bank A is not the original firmware; nothing written")
    boot_byte = read_twice(pico, BOOT_BYTE, SECTOR)[0]
    if boot_byte not in (0, 1):
        raise PicoError("unexpected boot byte %02x; nothing written" % boot_byte)
    if boot_byte:
        write_and_verify(pico, BOOT_BYTE, original_boot_sector)
        show("boot byte 01 -> 00 while bank B is rewritten")
    show("bank A is intact and selected")

    new = package.image[BOOT_BYTE:BANK_END]
    write_changed_blocks(pico, BANK_B, read_twice(pico, BANK_B, BANK_SIZE), new)
    if read_twice(pico, BANK_B, BANK_SIZE) != new:
        raise PicoError("bank B is wrong; the original stays selected")
    require_original_bank_a(
        pico, original, "bank A changed; do not restart the monitor, restore your dump first"
    )
    write_and_verify(pico, BOOT_BYTE, b"\x01" + b"\xff" * (SECTOR - 1))
    show("boot byte 00 -> 01, verified. Done: unplug the monitor for 10 seconds.")


# --- commands


def require_permission(args):
    if not args.yes_write:
        raise PicoError("nothing written: add --yes-write")


def command_install(pico, _args):
    pico.enter_raw_mode()
    for name in DEVICE_FILES:
        data = (HERE / name).read_bytes()
        pico.run("f=open('%s','wb')" % name)
        for offset in range(0, len(data), 512):
            pico.run("f.write(%r)" % data[offset : offset + 512])
        pico.run("f.close()")
        copy = pico.run("import sys;sys.stdout.buffer.write(open('%s','rb').read())" % name)
        if copy.replace(b"\r\n", b"\n") != data:
            raise PicoError("copy of %s is wrong" % name)
    pico.restart()
    show("installed")


def command_wires(pico, _args):
    states = pico.wire_states()
    for index, name in enumerate(WIRE_NAMES):
        pulled_down, pulled_up, changes = states[index * 3 : index * 3 + 3]
        text = WIRE_STATES.get((pulled_down, pulled_up), "unclear")
        if changes:
            text += ", BUSY: %d changes" % changes
        show("%-10s %s" % (name, text))


def command_id(pico, args):
    pico.attach(args.hz)
    ids, status = read_ids(pico)
    show("ID", dict(Counter(ids)), "status", format_status(status), "expected", CHIP_ID)


def command_read(pico, args):
    if os.path.exists(args.file):
        raise PicoError("output file exists")
    pico.attach(args.hz)
    show("chip %s, status %s" % (CHIP_ID, format_status(require_chip(pico))))
    data = read_twice(pico, args.start or 0, args.length or FLASH_SIZE)
    with open(args.file, "wb") as file:
        file.write(data)
    show("two identical reads ->", args.file)


def attach_for_writing(pico, args, settings_may_be_protected):
    pico.attach(args.hz)
    status = require_chip(pico)
    show("chip %s, status %s" % (CHIP_ID, format_status(status)))
    require_unprotected(status, settings_may_be_protected)


def command_boot_a(pico, args):
    attach_for_writing(pico, args, settings_may_be_protected=True)
    original = load_original_dump()
    original_boot_sector = original[BOOT_BYTE:HEADER]
    old = read_twice(pico, BOOT_BYTE, SECTOR)
    require_original_bank_a(
        pico, original, "bank A is not the original 27GP95R firmware; nothing changed"
    )
    show("bank A is intact, boot byte %02x" % old[0])
    if old == original_boot_sector:
        show("already selected")
        return
    require_permission(args)
    write_and_verify(pico, BOOT_BYTE, original_boot_sector)
    show("boot byte %02x -> 00, verified" % old[0])


def command_write(pico, args):
    new = Path(args.file).read_bytes()
    start, length = args.start or 0, args.length or len(new)
    if start % BLOCK or length % BLOCK or len(new) != FLASH_SIZE:
        raise PicoError("need a 16 MB file and whole 64 KB blocks")
    attach_for_writing(pico, args, settings_may_be_protected=False)
    old = read_twice(pico, start, length)
    new = new[start : start + length]
    different = [
        "%06x" % (start + offset)
        for offset in range(0, length, BLOCK)
        if old[offset : offset + BLOCK] != new[offset : offset + BLOCK]
    ]
    show(len(different), "blocks differ", " ".join(different))
    require_permission(args)
    write_changed_blocks(pico, start, old, new)


def command_flash(pico, args):
    require_permission(args)
    GO_FILE.unlink(missing_ok=True)
    flash_package(pico, args.package, args.hz, wait_for_go)


COMMANDS = {
    "install": command_install,
    "wires": command_wires,
    "id": command_id,
    "read": command_read,
    "boot-a": command_boot_a,
    "write": command_write,
    "flash": command_flash,
}


def hex_number(text):
    return int(text, 16)


def parse_arguments(arguments):
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--hz", type=int, default=DEFAULT_FREQUENCY, help="SPI clock")
    common.add_argument("--port", help="/dev/cu.usbmodem...")
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name in COMMANDS:
        command = commands.add_parser(name, parents=[common])
        if name in ("read", "write"):
            command.add_argument("file")
            command.add_argument("start", nargs="?", type=hex_number)
            command.add_argument("length", nargs="?", type=hex_number)
        if name == "flash":
            command.add_argument("package")
        if name in ("boot-a", "write", "flash"):
            command.add_argument("--yes-write", action="store_true")
    args = parser.parse_args(arguments)
    if args.command in ("read", "write") and args.start is not None and args.length is None:
        parser.error("START needs LENGTH")
    return args


def main(arguments):
    args = parse_arguments(arguments)
    pico = PicoLink(args.port)
    action = COMMANDS[args.command]
    if args.command == "install":  # pf.py is not there yet
        action(pico, args)
        return
    pico.start_server()
    try:
        action(pico, args)
    finally:
        pico.stop_server()


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (PicoError, MonitorError) as error:
        print("STOPPED:", error)
        sys.exit(1)
