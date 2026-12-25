#!/usr/bin/env python3
"""Build a modified firmware package. Works offline, never touches a monitor.

patch.py does this by itself; this script is for other settings and tests.

  python3 make_package.py 27GP95R --level 20 --dim 0 --fine     what patch.py installs
  python3 make_package.py 27GP95R --level 5                     only a lower level at brightness 0

Starts from your dump, ../fw/27gp950.bin or ../fw/27gp95r.bin (made with dump_usb.py), or from an
unmodified LG package ..._STOCK*.zip in this folder. Needs node.
"""

import argparse

from lgmonitor import cli
from lgmonitor.errors import MonitorError
from lgmonitor.firmware_patch import PatchOptions
from lgmonitor.models import MODELS
from lgmonitor.package_builder import build_package


def four_levels(text):
    return tuple(int(level) for level in text.split(","))


def version_number(text):
    major, minor = text.split(".")
    return int(major), int(minor)


def parse_arguments(arguments):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("model", choices=MODELS)

    level = parser.add_mutually_exclusive_group(required=True)
    level.add_argument(
        "--level", type=int, help="level at brightness 0 (original: 20; 100%% is 109)"
    )
    level.add_argument(
        "--curve", type=four_levels, help="levels at 0, 30, 80 and 100%%, such as 5,50,95,109"
    )
    level.add_argument("--flat", action="store_true", help="test: almost the same level everywhere")
    parser.add_argument(
        "--all-curves", action="store_true", help="change brightness 0 of the HDR modes too"
    )

    current = parser.add_mutually_exclusive_group()
    current.add_argument("--current", type=int, help="test: this LED current at every brightness")
    current.add_argument(
        "--dim",
        type=int,
        help="LED current at brightness 0 (0 = no light), rising by 8 per step to at most 255",
    )
    parser.add_argument(
        "--fine",
        action="store_true",
        help="with --dim: rising with the square of the brightness, for finer steps near 0. "
        "With --dim 0 also adds the DDC commands E0 and E1 for ddc.py precise",
    )
    parser.add_argument(
        "--no-additional-precise-ddc-command",
        action="store_true",
        dest="brightness_only",
        help="leave these DDC commands out",
    )
    parser.add_argument(
        "--version", type=version_number, help="report another version, to see which firmware runs"
    )
    parser.add_argument("--out", help="name of the package")
    return parser.parse_args(arguments)


def main(arguments):
    args = parse_arguments(arguments)
    if args.fine and args.dim is None:
        raise MonitorError("--fine needs --dim")
    options = PatchOptions(
        curve=(args.level,) if args.level is not None else args.curve,
        flat=args.flat,
        all_curves=args.all_curves,
        fixed_current=args.current,
        dim=args.dim,
        fine=args.fine,
        light_command=args.fine and args.dim == 0 and not args.brightness_only,
        version=args.version,
    )
    path, changed = build_package(MODELS[args.model], options, args.out)
    print(path)
    print("%d bytes of the unpacked program changed, checksums OK." % changed)
    print("NOT tested on a monitor.")
    return 0


if __name__ == "__main__":
    cli.run(main)
