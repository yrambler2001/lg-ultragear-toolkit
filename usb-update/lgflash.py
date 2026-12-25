#!/usr/bin/env python3
"""Low-level access to the scaler's flash of an LG 27GP950 / 27GP95R over its USB cable.

For normal use take patch.py and dump_usb.py. This tool asks no questions.

  python3 lgflash.py info                            versions and the spare bank (safe)
  python3 lgflash.py read OUT.bin [START LENGTH]     read flash, hex numbers
  python3 lgflash.py plan PACKAGE.zip                show what write would do, changes nothing
  python3 lgflash.py write PACKAGE.zip --yes-write   write the spare bank B, verify and select it
  python3 lgflash.py rewrite PACKAGE.zip --yes-write the same while bank B is running
  python3 lgflash.py switch-old --yes-write          select the original firmware in bank A

write refuses anything except: matching model, bank A running, bank B spare. Flash 000000-010000 is
never written, and the boot byte at 010000 only after every block was verified. After every command
except info and plan the monitor needs its power cable unplugged for 10 seconds.
"""

import argparse
import os
import time

from lgmonitor import cli, flashing
from lgmonitor.errors import MonitorError
from lgmonitor.flash_access import BANK_B, BANK_B_END, FlashAccess
from lgmonitor.image import check_image, load_package
from lgmonitor.monitor import Monitor
from lgmonitor.original_firmware import FLASH_SIZE
from lgmonitor.usb_bridge import UsbBridge


def hex_number(text):
    return int(text, 16)


def parse_arguments(arguments):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("info")
    read = commands.add_parser("read")
    read.add_argument("output")
    read.add_argument("start", nargs="?", type=hex_number, default=0)
    read.add_argument("length", nargs="?", type=hex_number)
    for name in ("plan", "write", "rewrite"):
        command = commands.add_parser(name)
        command.add_argument("package")
        command.add_argument("--yes-write", action="store_true")
    commands.add_parser("switch-old").add_argument("--yes-write", action="store_true")
    args = parser.parse_args(arguments)
    if args.command == "read":
        if args.start and args.length is None:
            parser.error("START needs LENGTH")
        args.length = args.length or FLASH_SIZE
    return args


def require_permission(args):
    if not args.yes_write:
        raise MonitorError("nothing written: add --yes-write")


class Progress:
    """Shows percentage and speed, at most every two seconds."""

    def __init__(self):
        self.start = self.shown = time.time()

    def __call__(self, done, total):
        now = time.time()
        if now - self.shown > 2:
            self.shown = now
            speed = done / 1024 / (now - self.start)
            print("\r%5.1f%%  %.1f KB/s " % (100 * done / total, speed), end="", flush=True)


def read(monitor, info, args):
    if not info.model:
        raise MonitorError("unknown monitor")
    if os.path.exists(args.output):
        raise MonitorError("output file exists")
    with FlashAccess(monitor.bus) as flash:
        print("flash chip", flash.chip_id.hex())
        progress = Progress()
        data = flash.read_range(args.start, args.length, progress)
        seconds = time.time() - progress.start
    with open(args.output, "wb") as file:
        file.write(data)
    print("\nread %d bytes in %.0f s -> %s" % (len(data), seconds, args.output))


def switch_old(monitor, info, args):
    if not info.model or not info.runs_bank_b:
        raise MonitorError("bank B is not the active bank")
    require_permission(args)
    with FlashAccess(monitor.bus) as flash:
        flashing.select_original(flash)


def write(monitor, info, args, package):
    rewrite = args.command == "rewrite"
    boot_byte = flashing.boot_byte_for(info, package, rewrite)
    if rewrite:
        print("will check bank A and select it first")
    print(
        "will write %06x-%06x (bank B), verify it, then set the boot byte to %02x"
        % (BANK_B, BANK_B_END, boot_byte)
    )
    if args.command == "plan":
        return
    require_permission(args)
    with FlashAccess(monitor.bus) as flash:
        action = flashing.rewrite_bank_b if rewrite else flashing.write_bank_b
        action(flash, package.image, boot_byte)


def main(arguments):
    args = parse_arguments(arguments)
    package = None
    if args.command in ("plan", "write", "rewrite"):
        package = load_package(args.package)
        level = check_image(package.image, package.model)
        print("package: %s, 0%% level %d, checksums OK" % (package.model.name, level))

    monitor = Monitor(UsbBridge())
    info = monitor.info()
    print(info)
    if args.command == "info":
        return 0
    if args.command == "read":
        read(monitor, info, args)
    elif args.command == "switch-old":
        switch_old(monitor, info, args)
    else:
        write(monitor, info, args, package)
    if args.command != "plan":
        print("Done. " + cli.POWER_CYCLE)
    return 0


if __name__ == "__main__":
    cli.run(main)
