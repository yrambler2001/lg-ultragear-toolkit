"""The changes to the unpacked main program.

The brightness curves that count are the ones for the panel LM270WR8-SSA1. The firmware copies them
over the general ones at every start, so changing the general ones has no effect.
"""

import struct
from dataclasses import dataclass

from . import light_command
from .aeon_assembler import R3, Assembler, encode_call
from .errors import MonitorError
from .image import CURVE_COUNT, is_rising, read_curve
from .models import PROGRAM_BASE, format_version

# level at brightness 0, 30, 80 and 100%
STOCK_CURVES = (
    (20, 50, 95, 109),
    (45, 87, 173, 255),
    (20, 50, 95, 109),
    (20, 58, 135, 189),
    (20, 58, 135, 189),
    (20, 58, 135, 189),
)
NORMAL_CURVES = (0, 2)  # normal SDR picture modes
HDR_CURVES = (3, 4, 5)
FLAT_CURVE = (60, 61, 62, 66)

FULL_CURRENT = 255
# r10 and r11 in the original backlight code
CURRENT, WORK_AREA = 10, 11
WORK_BRIGHTNESS = 0x19C
WORK_CURRENT = light_command.WORK_CURRENT


@dataclass(frozen=True)
class PatchOptions:
    curve: tuple[int, ...] | None = None  # one level (for brightness 0) or all four
    flat: bool = False  # test: almost the same level at every brightness
    all_curves: bool = False  # change brightness 0 of the HDR modes too
    fixed_current: int | None = None  # test: this LED current at every brightness
    dim: int | None = None  # LED current at brightness 0; it rises with the brightness
    fine: bool = False  # the current rises with the square of the brightness
    light_command: bool = False  # add the DDC commands E0 and E1
    version: tuple[int, int] | None = None  # report another version, for tests


def _replace(program, offset, old, new):
    if len(old) != len(new) or program[offset : offset + len(old)] != old:
        raise MonitorError("unexpected code at %06x" % offset)
    program[offset : offset + len(old)] = new


def _set_curve(program, model, index, curve):
    offset = model.brightness_curves
    maximum = read_curve(program, offset, index)[3]
    if len(curve) != 4 or not is_rising(curve) or curve[3] > maximum:
        raise MonitorError(
            "levels must rise, start above 0 and stay within the stock maximum %d: %s"
            % (maximum, curve)
        )
    struct.pack_into("<4H", program, offset + 8 * index, *curve)


def _change_curves(program, model, options):
    if options.flat:
        for index in range(CURVE_COUNT):
            _set_curve(program, model, index, FLAT_CURVE)
        return
    for index in NORMAL_CURVES:
        rest = STOCK_CURVES[index][len(options.curve) :]
        _set_curve(program, model, index, (*options.curve, *rest))
    if options.all_curves:
        for index in HDR_CURVES:
            _set_curve(program, model, index, (options.curve[0], *STOCK_CURVES[index][1:]))


def _set_fixed_current(program, model, current):
    """Replaces "store ff in field 206", which is never read, by "r10 = current"."""
    if not 16 <= current <= FULL_CURRENT:
        raise MonitorError("--current must be 16 to 255")
    offset = model.backlight_code
    if program[offset + 18 : offset + 22] != bytes.fromhex("f94b021c"):
        raise MonitorError("unexpected code at %06x" % (offset + 18))
    old = bytes.fromhex("995ff94b0206")
    _replace(program, offset, old, old[:2] + bytes([0xC9, 0x40, 0, current]))


def _current_code(address, model, dim, fine) -> bytes:
    """Start of the backlight update: LED current = dim + 8 x brightness, at most 255.

    fine: the square of the brightness instead of 8 x brightness.
    """
    if fine:
        last_brightness = int((FULL_CURRENT - dim) ** 0.5)
    else:
        last_brightness = (FULL_CURRENT - dim) // 8
    asm = Assembler(address)
    asm.jal(model.read_brightness)
    asm.sh(WORK_BRIGHTNESS, WORK_AREA, R3)
    if fine:
        asm.mul(CURRENT, R3, R3)
    else:
        asm.slli(CURRENT, R3, 3)
    asm.addi(CURRENT, CURRENT, dim)
    asm.sfleui(R3, last_brightness)
    asm.bf("store")
    asm.movi(CURRENT, -1)
    asm.label("store")
    asm.sb(WORK_CURRENT, WORK_AREA, CURRENT)
    return asm.assemble()


def _set_current_by_brightness(program, model, dim, fine):
    """Makes room by dropping stores to fields that are never read, or always set again before."""
    if not 0 <= dim <= 127:
        raise MonitorError("--dim must be 0 to 127")
    offset = model.backlight_code
    address = PROGRAM_BASE + offset
    old = (
        bytes.fromhex("995ff94b0206f80b0207")
        + encode_call(address + 10, model.read_brightness)
        + bytes.fromhex("ec6b019df94b021cf80b021d")
    )
    _replace(program, offset, old, _current_code(address, model, dim, fine))


def _set_version(program, model, version):
    major, minor = version
    if major != 4 or minor not in model.test_versions:
        raise MonitorError(
            "%s test versions must be %s to %s (the tools tell the models apart by version)"
            % (
                model.name,
                format_version((4, model.test_versions[0])),
                format_version((4, model.test_versions[-1])),
            )
        )
    old = bytes([0x98, 0xE0 | model.version[1]])  # movi r7, minor
    _replace(program, model.version_instruction, old, bytes([0x98, 0xE0 | minor]))


def apply_patch(program, model, options) -> bytes:
    """Returns the changed program. Refuses anything but the exact original."""
    curves = tuple(
        read_curve(program, model.brightness_curves, index) for index in range(CURVE_COUNT)
    )
    if curves != STOCK_CURVES:
        raise MonitorError("this is not an original program")
    result = bytearray(program)
    _change_curves(result, model, options)
    if options.fixed_current is not None:
        _set_fixed_current(result, model, options.fixed_current)
    if options.dim is not None:
        _set_current_by_brightness(result, model, options.dim, options.fine)
    if options.light_command:
        light_command.install(result, model.hooks)
    if options.version:
        _set_version(result, model, options.version)
    return bytes(result)
