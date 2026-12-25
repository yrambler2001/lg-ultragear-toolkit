"""Raw access to the scaler's flash chip through the USB bridge ("flash mode").

The byte sequences are the ones LG OnScreen Control 7.39 sends. In flash mode the picture may
freeze, and afterwards the monitor needs its power cable unplugged for 10 seconds.
"""

import time

from .errors import MonitorError

BLOCK = 0x10000
PAGE = 0x100
BANK_BLOCKS = 26
BANK_A = 0x010000
BANK_B = 0x800000
BANK_B_END = BANK_B + BANK_BLOCKS * BLOCK
BOOT_BYTE = 0x010000  # low digit: 0 = bank A, 1 = bank B is started. High digit: resource bank
MAX_READ = 56

# I2C addresses
VIDEO_CHIP = 0x5B
SCALER_DEBUG = 0x59
SCALER_FLASH = 0x49
# I2C options for one transfer that is sent in several parts
OPTION_BEGIN = 1
OPTION_MIDDLE = 0x40
OPTION_END = 0x42

FLASH_CHIP_IDS = (bytes.fromhex("ef4018"), bytes.fromhex("c84018"))
STATUS_BUSY = 0x01

CMD_WRITE_STATUS = 0x01
CMD_PROGRAM = 0x02
CMD_READ = 0x03
CMD_READ_STATUS = 0x05
CMD_WRITE_ENABLE = 0x06
CMD_ERASE_4K = 0x20
CMD_READ_ID = 0x9F
CMD_ERASE_64K = 0xD8

DEBUG_PASSWORD = b"SERDB"
FLASH_PASSWORD = b"MSTAR"
CHANNEL_A = (0x80, 0x82, 0x84, 0x51, 0x7F, 0x37, 0x61, 0x35, 0x71)
CHANNEL_B = (0x80, 0x82, 0x85, 0x53, 0x7F, 0x35, 0x71)
CHANNEL_VIDEO = (0x81, 0x83, 0x84, 0x53, 0x7F, 0x35, 0x71)
CHANNEL_END = (0x34, 0x45)
# video chip registers that let flash commands through: register, value, read back?
BYPASS_REGISTERS = (
    (0x33F, 0x11, True),
    (0x4BA, 0x0F, True),
    (0x412, 0x00, True),
    (0x4B8, 0x20, False),
    (0x4B9, 0x20, False),
    (0x4B4, 0x01, False),
    (0x4B5, 0xFE, False),
    (0x4B6, 0x00, True),
    (0x4B7, 0xE0, True),
)


def address_bytes(address) -> bytes:
    return address.to_bytes(3, "big")


class FlashAccess:
    """Use as a context manager: entering switches flash mode on, leaving switches it off."""

    def __init__(self, bus, sleep=time.sleep):
        self.bus = bus
        self.sleep = sleep
        self.active = False
        self.chip_id = b""
        self.trace = []  # what happened while switching flash mode on, for troubleshooting

    def __enter__(self):
        try:
            self.enter()
        except BaseException:
            self._leave_quietly()
            raise
        return self

    def __exit__(self, error_type, _error, _traceback):
        if error_type:
            self._leave_quietly()  # the first error is the one to report
        else:
            self.leave()

    def _leave_quietly(self):
        try:
            self.leave()
        except MonitorError as error:
            self.trace.append("leaving flash mode: %s" % error)

    # --- flash mode

    def _send_each(self, chip, values):
        for value in values:
            self.bus.write(chip, [value])

    def _write_register(self, chip, register, value):
        self.bus.write(chip, [0x10, *register, value])

    def _read_register(self, chip, register) -> int:
        self.bus.write(chip, [0x10, *register], OPTION_BEGIN)
        return self.bus.read(chip, 1)[0]

    def _open_video_chip(self):
        """Let flash commands through the video chip, which sits in between."""
        self.bus.write(VIDEO_CHIP, [0x45])
        self.bus.write(VIDEO_CHIP, DEBUG_PASSWORD)
        self._send_each(VIDEO_CHIP, CHANNEL_B)
        register = (0x00, 0x10, 0x1E, 0x29)
        value = self._read_register(VIDEO_CHIP, register)
        self._write_register(VIDEO_CHIP, register, value & 0xFE)

        self.bus.write(VIDEO_CHIP, DEBUG_PASSWORD)
        self._send_each(VIDEO_CHIP, CHANNEL_VIDEO)
        for number, value, read_back in BYPASS_REGISTERS:
            register = (0x00, 0x00, number >> 8, number & 0xFF)
            self._write_register(VIDEO_CHIP, register, value)
            if not read_back:
                continue
            try:
                result = "%02x" % self._read_register(VIDEO_CHIP, register)
            except MonitorError as error:
                # expected, LG's app ignores it too: the chip stops answering once it is bypassed
                result = str(error)
            self.trace.append("%04x<-%02x read %s" % (number, value, result))

    def _open_debug_port(self, channel):
        self.bus.write(SCALER_DEBUG, DEBUG_PASSWORD)
        self.bus.write(SCALER_DEBUG, [0x10, 0xC0, 0xC1, 0x53])
        self.bus.write(SCALER_DEBUG, [0x10, 0x1F, 0xC1, 0x53])
        self._send_each(SCALER_DEBUG, channel)

    def enter(self, open_video_chip=True):
        self.active = True
        if open_video_chip:
            self._open_video_chip()

        self._open_debug_port(CHANNEL_A)
        value = self._read_register(SCALER_DEBUG, (0x04, 0x26))
        self._write_register(SCALER_DEBUG, (0x04, 0x26), value | 1)
        value = self._read_register(SCALER_DEBUG, (0x04, 0x28))
        self._write_register(SCALER_DEBUG, (0x04, 0x28), value & 0xFE)
        self._send_each(SCALER_DEBUG, CHANNEL_END)

        self._open_debug_port(CHANNEL_B)
        register = (0x00, 0x10, 0x0F, 0xD7)
        value = self._read_register(SCALER_DEBUG, register)
        self._write_register(SCALER_DEBUG, register, value | 0x80)

        self.bus.write(SCALER_FLASH, FLASH_PASSWORD)
        self.sleep(0.1)
        self.bus.write(SCALER_FLASH, FLASH_PASSWORD)
        self.sleep(0.05)
        self.chip_id = self._wait_for_chip()
        if self.chip_id not in FLASH_CHIP_IDS:
            raise MonitorError("unexpected flash chip id " + self.chip_id.hex())

    def _wait_for_chip(self, tries=5) -> bytes:
        for attempt in range(1, tries + 1):
            try:
                self.wait_until_ready()
                return self.read_id()
            except MonitorError as error:
                self.trace.append("flash: %s" % error)
                self.sleep(0.05)
                if attempt == tries:
                    raise

    def enter_again(self):
        """Switch flash mode on after it was lost.

        The video chip no longer answers when it is still bypassed; then only the rest is needed.
        """
        try:
            self.enter()
        except MonitorError:
            self.enter(open_video_chip=False)

    def leave(self):
        if not self.active:
            return
        value = self._read_register(SCALER_DEBUG, (0x04, 0x26))
        self._write_register(SCALER_DEBUG, (0x04, 0x26), value & 0xFE)
        self.bus.write(SCALER_DEBUG, [0x10, 0xC0, 0xC1, 0xFF])
        self.bus.write(SCALER_DEBUG, [0x10, 0x1F, 0xC1, 0xFF])
        self.bus.write(SCALER_DEBUG, [0x45])
        self.bus.write(SCALER_FLASH, [0x24])
        self.active = False

    # --- reading

    def command(self, data, reply_length=0) -> bytes:
        self.bus.write(SCALER_FLASH, [0x10, *data])
        reply = b""
        if reply_length:
            self.bus.write(SCALER_FLASH, [0x11])
            reply = self.bus.read(SCALER_FLASH, reply_length)
        self.bus.write(SCALER_FLASH, [0x12])
        return reply

    def read_id(self) -> bytes:
        return self.command([CMD_READ_ID], 3)

    def wait_until_ready(self, tries=400):
        for _ in range(tries):
            if not self.command([CMD_READ_STATUS], 1)[0] & STATUS_BUSY:
                return
            self.sleep(0.01)
        raise MonitorError("flash stays busy")

    def read(self, address, length) -> bytes:
        """At most 56 bytes."""
        return self.command([CMD_READ, *address_bytes(address)], length)

    def read_confirmed(self, address, length) -> bytes:
        """At most 56 bytes, read until two reads in a row agree."""
        for _ in range(5):
            data = self.read(address, length)
            if data == self.read(address, length):
                return data
        raise MonitorError("unstable reads at %06x" % address)

    def read_range(self, address, length, progress=None) -> bytes:
        """Any length. progress(bytes done, bytes in all) is called after every piece."""
        data = bytearray()
        while len(data) < length:
            data += self.read(address + len(data), min(MAX_READ, length - len(data)))
            if progress:
                progress(len(data), length)
        return bytes(data)

    # --- writing. Only bank B and the sector of the boot byte can be changed.

    @staticmethod
    def _require_bank_b(address):
        if not BANK_B <= address < BANK_B_END:
            raise ValueError("refusing to write outside bank B: %06x" % address)

    def _write_enable(self):
        self.command([CMD_WRITE_ENABLE])
        self.sleep(0.001)

    def unprotect(self):
        self._write_enable()
        self.command([CMD_WRITE_STATUS, 0])
        self.wait_until_ready()

    def erase_block(self, address):
        self._require_bank_b(address)
        self._write_enable()
        self.command([CMD_ERASE_64K, *address_bytes(address)])
        self.wait_until_ready()

    def program_page(self, address, data):
        self._require_bank_b(address)
        if len(data) != PAGE or address % PAGE:
            raise ValueError("need one whole page")
        self._write_enable()
        first, *middle, last = data[:50], data[50:105], data[105:160], data[160:215], data[215:]
        start = bytes([0x10, CMD_PROGRAM, *address_bytes(address)])
        self.bus.write(SCALER_FLASH, start + first, OPTION_BEGIN)
        for part in middle:
            self.bus.write(SCALER_FLASH, part, OPTION_MIDDLE)
        self.bus.write(SCALER_FLASH, last, OPTION_END)
        self.bus.write(SCALER_FLASH, [0x12])
        self.wait_until_ready()

    def write_boot_byte(self, value):
        self._write_enable()
        self.command([CMD_ERASE_4K, *address_bytes(BOOT_BYTE)])
        self.wait_until_ready()
        self._write_enable()
        self.command([CMD_PROGRAM, *address_bytes(BOOT_BYTE), value])
        self.wait_until_ready()
