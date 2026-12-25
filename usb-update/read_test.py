#!/usr/bin/env python3
"""Quick test of the USB connection: compares three ranges of the flash with your dump in ../fw.

Reads only. 800000 is expected to differ once bank B has been written. The monitor needs its power
cable unplugged for 10 seconds afterwards.
"""

import time

from lgmonitor import cli
from lgmonitor.errors import MonitorError
from lgmonitor.flash_access import FlashAccess
from lgmonitor.monitor import Monitor
from lgmonitor.paths import find_dump
from lgmonitor.usb_bridge import UsbBridge

RANGES = ((0x010000, 0x4000), (0x034000, 0x8000), (0x800000, 0x4000))


def enter_with_retries(flash, tries=3):
    for attempt in range(1, tries + 1):
        try:
            flash.enter()
            return
        except MonitorError as error:
            print("attempt %d failed: %s | trace: %s" % (attempt, error, flash.trace), flush=True)
            if attempt == tries:
                raise
            flash.trace.clear()
            try:
                flash.leave()
            except MonitorError as leave_error:
                print("  leaving failed:", leave_error)
            time.sleep(1)


def compare(flash, dump, address, length):
    start = time.time()
    data = flash.read_range(address, length)
    seconds = time.time() - start
    expected = dump[address : address + length]
    different = [i for i, (a, b) in enumerate(zip(data, expected, strict=True)) if a != b]
    if different:
        result = "%d bytes differ, first at %06x" % (len(different), address + different[0])
    else:
        result = "IDENTICAL to the dump"
    speed = length / 1024 / seconds
    print("%06x +%x: %s  %.1f KB/s" % (address, length, result, speed), flush=True)


def main(_arguments):
    monitor = Monitor(UsbBridge())
    info = monitor.info()
    print(info)
    path = find_dump(info.model) if info.model else None
    if not path:
        raise MonitorError("there is no dump of this monitor in ../fw")
    dump = path.read_bytes()
    flash = FlashAccess(monitor.bus)
    try:
        enter_with_retries(flash)
        print("flash mode OK, chip", flash.chip_id.hex(), flush=True)
        for address, length in RANGES:
            compare(flash, dump, address, length)
    finally:
        flash.leave()
    print(cli.POWER_CYCLE)
    return 0


if __name__ == "__main__":
    cli.run(main)
