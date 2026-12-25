#!/usr/bin/env python3
"""For a 27GP95R that no longer starts: select the original firmware when its USB device appears.

  python3 rescue.py --yes-write [--minutes 15]     then plug the monitor's power in

The device may appear only briefly, so this skips the 4-minute check of bank A. It compares only the
header of bank A with the original firmware. Changes nothing but the boot byte.
"""

import argparse
import time

from lgmonitor import cli, flashing
from lgmonitor.errors import MonitorError, NoMonitorFound
from lgmonitor.flash_access import BOOT_BYTE, FlashAccess
from lgmonitor.image import HEADER
from lgmonitor.models import MODELS
from lgmonitor.original_firmware import find_original
from lgmonitor.usb_bridge import UsbBridge

MODEL = MODELS["27GP95R"]
HEADER_LENGTH = 32
ERASED = 0xFF  # an interrupted write leaves the boot byte like this


class NotPossible(MonitorError):
    """Trying again would not help."""


def rescue(flash, header, log=print):
    flash.enter()
    old = flash.read_confirmed(BOOT_BYTE, 1)[0]
    log("flash chip %s, boot byte %02x" % (flash.chip_id.hex(), old))
    if flash.read_confirmed(HEADER, HEADER_LENGTH) != header:
        raise NotPossible("bank A is not the original 27GP95R firmware; nothing changed")
    if old == 0x00:
        log("bank A is already selected")
        return
    if old not in (0x01, ERASED):
        raise NotPossible("unexpected boot byte %02x; nothing changed" % old)
    flash.unprotect()
    flashing.set_boot_byte(flash, old, 0x00, log)


def wait_and_rescue(header, minutes):
    deadline = time.time() + 60 * minutes
    last_problem = ""
    print("waiting for the monitor on USB", flush=True)
    while time.time() < deadline:
        try:
            bridge = UsbBridge(MODEL.name)
        except MonitorError as error:
            if not isinstance(error, NoMonitorFound) and str(error) != last_problem:
                last_problem = str(error)
                print(last_problem, flush=True)
            time.sleep(0.2)
            continue
        print(time.strftime("%T"), "USB device found", flush=True)
        try:
            rescue(FlashAccess(bridge), header)
            return
        except NotPossible:
            raise
        except MonitorError as error:
            print(time.strftime("%T"), "try failed:", error, flush=True)
            time.sleep(0.3)
    raise MonitorError("the monitor did not appear or could not be switched")


def main(arguments):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--yes-write", action="store_true", required=True)
    parser.add_argument("--minutes", type=int, default=15, help="how long to wait")
    args = parser.parse_args(arguments)
    image, _ = find_original(MODEL)
    wait_and_rescue(image[HEADER : HEADER + HEADER_LENGTH], args.minutes)
    print("Done. " + cli.POWER_CYCLE)
    return 0


if __name__ == "__main__":
    cli.run(main)
