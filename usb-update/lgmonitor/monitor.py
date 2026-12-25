"""Normal DDC/CI requests to a monitor, over USB or over the video cable."""

import functools
import operator
import time
from dataclasses import dataclass

from .errors import MonitorError
from .models import Model, format_version, model_for_version

DDC_ADDRESS = 0x37
HOST_ADDRESS = 0x51
# start values of the checksums, as DDC/CI defines them
REQUEST_CHECKSUM = 0x6E
REPLY_CHECKSUM = 0x50
REPLY_LENGTH = 11

VCP_BRIGHTNESS = 0x10
VCP_VERSION = 0xC9
VCP_RESOURCE_VERSION = 0xCF
VCP_SPARE_BANK = 0xFB
VCP_SPARE_RESOURCES = 0x50
# our own commands, see light_command.py
VCP_PAIR = 0xE0
VCP_LIGHT = 0xE1
LIGHT_MAXIMUM = 10000

BANK_A, BANK_B = 1, 2  # as the monitor reports them


def checksum(data, start) -> int:
    return functools.reduce(operator.xor, data, start)


@dataclass(frozen=True)
class VcpReply:
    high: int
    low: int
    maximum: int

    @property
    def value(self) -> int:
        return self.high << 8 | self.low


@dataclass(frozen=True)
class MonitorInfo:
    version: tuple[int, int]
    model: Model | None  # None: unknown monitor or firmware
    resource_version: str
    spare_bank: int
    spare_resources: int

    @property
    def runs_bank_b(self) -> bool:
        return self.spare_bank == BANK_A

    def __str__(self):
        return "model %s, version %s, resources %s, spare bank %d, spare resources %d" % (
            self.model.name if self.model else "unknown",
            format_version(self.version),
            self.resource_version,
            self.spare_bank,
            self.spare_resources,
        )


class Monitor:
    """bus: anything with write(address, data) and read(address, length)."""

    def __init__(self, bus, sleep=time.sleep):
        self.bus = bus
        self.sleep = sleep

    def get_vcp(self, code, tries=4, wait_factor=1.0) -> VcpReply:
        request = bytes([HOST_ADDRESS, 0x82, 0x01, code])
        request += bytes([checksum(request, REQUEST_CHECKSUM)])
        problem = ""
        for attempt in range(tries):
            self.bus.write(DDC_ADDRESS, request)
            self.sleep((0.25 + 0.25 * attempt) * wait_factor)
            try:
                reply = self.bus.read(DDC_ADDRESS, REPLY_LENGTH)
            except MonitorError as error:
                problem = str(error)
                continue
            valid = checksum(reply[:10], REPLY_CHECKSUM) == reply[10]
            if valid and reply[2] == 0x02 and reply[4] == code:
                return VcpReply(reply[8], reply[9], reply[6] << 8 | reply[7])
            problem = reply.hex()
            self.sleep(0.3 * wait_factor)
        raise MonitorError("no valid answer to DDC request %02X (%s)" % (code, problem))

    def get_vcp_fast(self, code) -> VcpReply:
        """Read with short waits; the normal waits only if that fails."""
        try:
            return self.get_vcp(code, wait_factor=0.25)
        except MonitorError:
            return self.get_vcp(code)

    def set_vcp(self, code, value, wait=0.2):
        message = bytes([HOST_ADDRESS, 0x84, 0x03, code, value >> 8, value & 0xFF])
        self.bus.write(DDC_ADDRESS, message + bytes([checksum(message, REQUEST_CHECKSUM)]))
        self.sleep(wait)

    def version(self) -> tuple[int, int]:
        reply = self.get_vcp_fast(VCP_VERSION)
        return reply.high, reply.low

    def info(self) -> MonitorInfo:
        version = self.get_vcp(VCP_VERSION)
        resources = self.get_vcp(VCP_RESOURCE_VERSION)
        spare_bank = self.get_vcp(VCP_SPARE_BANK)
        spare_resources = self.get_vcp(VCP_SPARE_RESOURCES)
        return MonitorInfo(
            version=(version.high, version.low),
            model=model_for_version((version.high, version.low)),
            resource_version="%x.%02x" % (resources.high, resources.low),
            spare_bank=spare_bank.low,
            spare_resources=spare_resources.low,
        )

    def has_light_command(self, fast=False) -> bool:
        """Does it run our patch? Other firmware answers "unknown code", with another maximum."""
        reply = self.get_vcp_fast(VCP_LIGHT) if fast else self.get_vcp(VCP_LIGHT)
        return reply.maximum == LIGHT_MAXIMUM
