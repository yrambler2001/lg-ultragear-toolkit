#!/usr/bin/env python3
"""Set the light of the LG monitors over the video cable (Apple Silicon Mac). No USB cable needed.

  python3 ddc.py                list the monitors: number, firmware, present values
  python3 ddc.py rough 1 10     monitor 1: its own brightness, like the slider in its menu.
                                Whole numbers from 0 to 100, no decimals
  python3 ddc.py precise 1 2.1  monitor 1: the same scale with decimals and a smooth fade.
                                0 (no light) to 100; "off" = back to the monitor's own brightness
  python3 ddc.py pair 1 20 7    monitor 1: the two raw numbers, backlight level (20-255) and LED
                                current (0-255, 0 = no light). At once, can flash for 20 ms

A monitor keeps its number while it is connected. After reconnecting it or restarting the Mac, look
at the list again.

precise and pair need the patched firmware (patch.py). While active, rough and the monitor's menu
have no effect. The setting is forgotten when the monitor loses power.
"""

import argparse

from lgmonitor import cli, light_control
from lgmonitor.errors import MonitorError
from lgmonitor.models import format_version, model_for_version
from lgmonitor.monitor import VCP_BRIGHTNESS
from lgmonitor.video_cable import connected_monitors


def monitor_number(text):
    if not text.isdigit():
        raise argparse.ArgumentTypeError(
            'give the number of the monitor instead of "%s"; "ddc.py" lists them' % text
        )
    return int(text)


def whole_number(text):
    try:
        return int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(
            '"%s" is not a whole number. For decimals and "off" use precise' % text
        ) from None


def position_or_off(text):
    """None stands for "off"."""
    if text == "off":
        return None
    try:
        return float(text)
    except ValueError:
        raise argparse.ArgumentTypeError('"%s" is not a number or "off"' % text) from None


def parse_arguments(arguments):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", metavar="rough | precise | pair")

    rough = commands.add_parser("rough", help="the monitor's own brightness")
    rough.add_argument("monitor", type=monitor_number)
    rough.add_argument("brightness", type=whole_number, help="0 to 100, no decimals")

    precise = commands.add_parser("precise", help="light with decimals and a fade")
    precise.add_argument("monitor", type=monitor_number)
    precise.add_argument("position", type=position_or_off, help='0 to 100, or "off"')

    pair = commands.add_parser("pair", help="backlight level and LED current")
    pair.add_argument("monitor", type=monitor_number)
    pair.add_argument("level", type=whole_number, help="20 to 255")
    pair.add_argument("current", type=whole_number, help="0 to 255")
    return parser.parse_args(arguments)


def print_monitors(monitors):
    for number, monitor in monitors:
        try:
            info = monitor.info()
        except MonitorError:
            print("%d: no usable answer (not one of these LG monitors?)" % number)
            continue
        if not info.model:
            print("%d: unknown monitor or firmware" % number)
            continue
        bank = "B" if info.runs_bank_b else "A"
        version = format_version(info.version)
        print("%d: %s, firmware %s, bank %s" % (number, info.model.name, version, bank))
        print("   rough    %d" % monitor.get_vcp(VCP_BRIGHTNESS).low)
        if monitor.has_light_command(fast=True):
            print("   precise  " + light_control.describe_light(monitor))
        else:
            print("   precise  not possible, not patched")


def find_monitor(monitors, number):
    """Returns the monitor and how to call it in messages."""
    monitor = dict(monitors).get(number)
    if not monitor:
        connected = ", ".join(str(n) for n, _ in monitors)
        raise MonitorError(
            'there is no monitor %d, connected: %s. "ddc.py" lists them' % (number, connected)
        )
    try:
        model = model_for_version(monitor.version())
    except MonitorError:
        raise MonitorError("monitor %d gives no usable answer" % number) from None
    if not model:
        raise MonitorError("monitor %d is not one of the supported LG monitors" % number)
    return monitor, "monitor %d (%s)" % (number, model.name)


def main(arguments):
    args = parse_arguments(arguments)
    monitors = connected_monitors()
    if not monitors:
        raise MonitorError("no external monitor found")
    if not args.command:
        print_monitors(monitors)
        return 0

    monitor, name = find_monitor(monitors, args.monitor)
    if args.command == "rough":
        light_control.set_brightness(monitor, args.brightness)
        print("%s: rough %d" % (name, monitor.get_vcp(VCP_BRIGHTNESS).low))
        return 0

    if not monitor.has_light_command(fast=True):
        raise MonitorError(
            "%s does not run the firmware with the precise light command (patch.py)" % name
        )
    if args.command == "pair":
        light_control.set_pair(monitor, args.level, args.current)
        print("%s: level %d, current %d" % (name, args.level, args.current))
    elif args.position is None:
        light_control.release_light(monitor)
        print("%s: back to its own brightness" % name)
    else:
        light_control.set_light(monitor, args.position)
        if args.position:
            print("%s: precise %g" % (name, args.position))
        else:
            print("%s: no light. Light again: ddc.py precise %d off" % (name, args.monitor))
    return 0


if __name__ == "__main__":
    cli.run(main)
