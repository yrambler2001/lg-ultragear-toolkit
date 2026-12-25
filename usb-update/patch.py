#!/usr/bin/env python3
"""Lower the minimum brightness of an LG 27GP950 or 27GP95R over its USB cable.

  python3 patch.py status         which monitor and firmware is connected (changes nothing)
  python3 patch.py                patch it: brightness 0 = no light, fine steps just above 0, and
                                  the precise light command for ddc.py
  python3 patch.py restore        go back to the original firmware
  python3 patch.py build 27GP950  only build the package, no monitor needed

Every change to a monitor is explained first and must be confirmed by typing the model name.
"""

import argparse

from lgmonitor import cli, flashing
from lgmonitor.errors import MonitorError
from lgmonitor.flash_access import FlashAccess
from lgmonitor.image import load_package
from lgmonitor.models import MODELS, format_version
from lgmonitor.monitor import Monitor
from lgmonitor.package_builder import standard_package
from lgmonitor.usb_bridge import UsbBridge

# minutes to write bank B; replacing a running patch also checks the original in bank A
WRITE_MINUTES = {"27GP950": 28, "27GP95R": 8}
REWRITE_MINUTES = {"27GP950": 33, "27GP95R": 12}

PATCH_NOTICE = """
Monitor: %(model)s, running %(version)s
Package: %(package)s
- The original firmware stays in bank A. The patched one goes to bank B, every block is verified.
- Takes about %(minutes)d minutes. Keep the Mac awake and do not touch the monitor or its cables.
- Set the brightness to about 30 first. The menu is dark at brightness 0.
- If the monitor does not start afterwards, it does NOT go back by itself. You then need
  ../pico-flasher or a programmer.
"""
RESTORE_NOTICE = """
This selects the original firmware in bank A again. It is checked first, about 4 minutes.
The patched one stays in bank B.
"""


def confirm(model, ask):
    answer = ask("Type %s to continue, anything else to stop: " % model.name)
    if answer.strip().upper() != model.name:
        raise MonitorError("stopped, nothing was changed")


def patch(monitor, info, with_light_command=True, ask=input, log=print):
    model = info.model
    path = standard_package(model, with_light_command)
    package = load_package(path)
    rewrite = info.runs_bank_b
    boot_byte = flashing.boot_byte_for(info, package, rewrite)
    log(
        PATCH_NOTICE
        % {
            "model": model.name,
            "version": format_version(info.version),
            "package": path.name,
            "minutes": (REWRITE_MINUTES if rewrite else WRITE_MINUTES)[model.name],
        }
    )
    confirm(model, ask)
    write = flashing.rewrite_bank_b if rewrite else flashing.write_bank_b
    with FlashAccess(monitor.bus, monitor.sleep) as flash:
        write(flash, package.image, boot_byte, log)
    log("\nDone. " + cli.POWER_CYCLE)
    log('Afterwards "python3 patch.py status" must say "patched".')
    log("The version number stays the original one.")


def restore(monitor, info, ask=input, log=print):
    if not info.runs_bank_b:
        log("Bank A is selected already: nothing to do.")
        return
    log(RESTORE_NOTICE)
    confirm(info.model, ask)
    with FlashAccess(monitor.bus, monitor.sleep) as flash:
        flashing.select_original(flash, log)
    log("\nDone. " + cli.POWER_CYCLE)


def describe_firmware(monitor, info) -> str:
    text = "patched" if info.runs_bank_b else "original"
    if monitor.has_light_command():
        text += ", with the precise light command"
    return "firmware: %s, selected bank: %s" % (text, "B" if info.runs_bank_b else "A")


def parse_arguments(arguments):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "action", nargs="?", default="patch", choices=["patch", "status", "restore", "build"]
    )
    parser.add_argument("model", nargs="?", choices=MODELS, help="only for build")
    parser.add_argument(
        "--no-additional-precise-ddc-command",
        action="store_true",
        dest="brightness_only",
        help='patch only the brightness, without the extra DDC command (then "ddc.py precise" '
        "does not work)",
    )
    return parser.parse_args(arguments)


def main(arguments):
    args = parse_arguments(arguments)
    with_light_command = not args.brightness_only
    if args.action == "build":
        if not args.model:
            raise MonitorError("say which model: " + " or ".join(MODELS))
        print(standard_package(MODELS[args.model], with_light_command))
        return 0

    if args.action != "status":
        cli.require_apps_closed()
    monitor = Monitor(UsbBridge())
    info = monitor.info()
    print(info)
    if not info.model:
        supported = " and ".join("%s (%s)" % (m.version_text, m.name) for m in MODELS.values())
        raise MonitorError(
            "firmware version %s is not known. The patch was made for %s and must be updated for "
            "any other one" % (format_version(info.version), supported)
        )
    print(describe_firmware(monitor, info))
    if args.action == "status":
        return 0
    with cli.keep_awake():
        if args.action == "restore":
            restore(monitor, info)
        else:
            patch(monitor, info, with_light_command)
    return 0


if __name__ == "__main__":
    cli.run(
        main,
        interrupted="STOPPED by you. If blocks were already being written, run it again before you "
        "restart the monitor.",
    )
