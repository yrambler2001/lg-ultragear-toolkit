"""Firmware images and LG's update packages: loading, and checking that the monitor could start."""

import os
import struct
import subprocess
import tempfile
import zlib
from dataclasses import dataclass

from .errors import MonitorError
from .models import MODELS, Model

HEADER = 0x11000
HEADER_FORMAT = "<9I"
HEADER_SIZE = struct.calcsize(HEADER_FORMAT)
PACKED_PROGRAM = 0x34880
BANK_END = 0x1B0000

CURVE_COUNT = 6
# highest level the original firmware uses in each brightness curve
CURVE_MAXIMUMS = (109, 255, 109, 189, 189, 189)
# distance from the panel's brightness curves to the general ones, which the firmware overwrites at
# every start
GENERAL_CURVES = 0x154


def _crc_table():
    table = []
    for index in range(256):
        value = index << 24
        for _ in range(8):
            value = (value << 1 ^ 0x04C11DB7) & 0xFFFFFFFF if value >> 31 else value << 1
        table.append(value)
    return table


_CRC_TABLE = _crc_table()


def crc32(data, value=0) -> int:
    """CRC-32 with polynomial 04c11db7, most significant bit first, start value 0."""
    for byte in data:
        value = (value << 8 & 0xFFFFFFFF) ^ _CRC_TABLE[value >> 24 ^ byte]
    return value


@dataclass(frozen=True)
class Header:
    """The understood part of the image header. Offsets count from the start of the image."""

    program_start: int
    program_end: int
    program_crc: int
    image_end: int

    @classmethod
    def parse(cls, data):
        fields = struct.unpack(HEADER_FORMAT, data[:HEADER_SIZE])
        return cls(fields[0], fields[3], fields[5], fields[8])


@dataclass(frozen=True)
class Package:
    model: Model
    image: bytes
    resource_version: str


def unpack_program(image) -> bytes:
    end = Header.parse(image[HEADER:]).program_end
    return zlib.decompressobj(-15).decompress(image[PACKED_PROGRAM:end])


def read_curve(program, offset, index=0):
    return struct.unpack_from("<4H", program, offset + 8 * index)


def is_rising(curve) -> bool:
    return 0 < curve[0] < curve[1] < curve[2] < curve[3]


def _check_boot_loader_view(image, header, program):
    """The image must hold the sizes the boot loader reads.

    The packed size is in the stub, the unpacked size 6 bytes before the end. A wrong value there
    stops the monitor from starting.
    """
    stub = header.program_start + 0x1147
    marker = image[stub : stub + 3]
    packed_size = struct.unpack_from("<I", image, stub + 3)[0]
    unpacked_size = struct.unpack_from("<I", image, header.program_end - 6)[0]
    if (
        marker != b"\xbe\xad\xde"
        or header.program_start + packed_size != header.program_end
        or unpacked_size != len(program)
    ):
        raise MonitorError(
            "the boot loader could not unpack this image: it reads size %d, real size %d"
            % (unpacked_size, len(program))
        )


def _check_curves(program, model):
    curves = model.brightness_curves
    general = curves + GENERAL_CURVES
    if read_curve(program, general - 8) != (57, 57, 29, 14):
        raise MonitorError("this image is not for the " + model.name)
    if read_curve(program, curves - 8) != (63, 63, 13, 2):
        raise MonitorError("panel table not found")
    for index, maximum in enumerate(CURVE_MAXIMUMS):
        curve = read_curve(program, curves, index)
        if not is_rising(curve) or curve[3] > maximum:
            raise MonitorError("unsafe brightness curve %s" % (curve,))
    curve = read_curve(program, general)
    if not is_rising(curve) or curve[3] > 4095:
        raise MonitorError("unsafe brightness curve %s" % (curve,))


def check_image(image, model) -> int:
    """Raises if the monitor could not start this image. Returns the level at brightness 0."""
    header = Header.parse(image[HEADER:])
    if len(image) != header.image_end + 4 or not PACKED_PROGRAM < header.program_end < BANK_END:
        raise MonitorError("unexpected image layout")
    program_crc = crc32(image[header.program_start : header.program_end])
    if crc32(image) or program_crc != header.program_crc:
        raise MonitorError("image checksum is wrong")
    program = unpack_program(image)
    _check_boot_loader_view(image, header, program)
    _check_curves(program, model)
    return read_curve(program, model.brightness_curves)[0]


def package_password(model) -> str:
    """The password LG's own app derives from the model name."""
    return model.name + "!LGdasusodkug!@#"


def load_package(path, model=None) -> Package:
    """Opens and checks a package. The model is taken from the file name unless it is given."""
    if not model:
        name = os.path.basename(path)
        model = next((m for m in MODELS.values() if "_%s_" % m.name in name), None)
    if not model:
        raise MonitorError("cannot tell the model from the file name")
    with tempfile.TemporaryDirectory() as folder:
        unzip = ["/usr/bin/unzip", "-q", "-P", package_password(model), path, "-d", folder]
        if subprocess.run(unzip).returncode:
            raise MonitorError("cannot open the package")
        with open(os.path.join(folder, "images.txt")) as file:
            entries = [line.strip().partition("=") for line in file]
        image_name = next(v for key, _, v in entries if key == "img" and "/Scaler/" in v)
        resource_version = next(value for key, _, value in entries if key == "res")
        with open(os.path.join(folder, image_name), "rb") as file:
            image = file.read()
    check_image(image, model)
    return Package(model, image, resource_version)
