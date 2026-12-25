"""A simulated monitor on the USB bridge: DDC/CI answers, flash mode and the flash chip itself."""

from lgmonitor.errors import MonitorError
from lgmonitor.monitor import REPLY_CHECKSUM, checksum

DDC, SCALER_FLASH, SCALER_DEBUG, VIDEO_CHIP = 0x37, 0x49, 0x59, 0x5B
LAST_BYPASS_WRITE = bytes([0x10, 0x00, 0x00, 0x04, 0xB7, 0xE0])
VIDEO_CHIP_SILENT = (bytes([0x00, 0x00, 0x04, 0xBA]), 0x0F)  # after this write it answers no more
FLASH_ID = bytes.fromhex("ef4018")
ERASE_SIZES = {0xD8: 0x10000, 0x20: 0x1000}


class SimulatedMonitor:
    """The bus of a monitor.

    die_after: the cable is pulled after this many transfers
    bad_page: programming this address goes wrong every time
    on_flash_read(address, data): may change the data, raise an error, or call lose_flash_mode()
    """

    def __init__(self, flash, version, die_after=None, bad_page=None, on_flash_read=None):
        self.flash = bytearray(flash)
        self.version = version
        self.die_after = die_after
        self.bad_page = bad_page
        self.on_flash_read = on_flash_read
        self.transfers = 0
        self.changed_addresses = []  # erased or programmed, in order

        self.flash_mode = False
        self.flash_mode_lost = False
        self.video_chip_open = False
        self._registers = {}
        self._register = b""
        self._ddc_answer = b""
        self._command = b""
        self._command_continues = False
        self._write_enabled = False

    def lose_flash_mode(self):
        self.flash_mode_lost = True

    # --- bus interface

    def write(self, address, data, option=3):
        data = bytes(data)
        self.transfers += 1
        if self.die_after and self.transfers > self.die_after:
            raise MonitorError("cable pulled")
        if address == DDC:
            self._ddc_answer = self._answer_ddc(data[3])
        elif address in (VIDEO_CHIP, SCALER_DEBUG):
            self._write_register(address, data, option)
        elif address == SCALER_FLASH:
            self._write_flash_port(data, option)
        else:
            raise AssertionError("unexpected I2C address %02x" % address)

    def read(self, address, length):
        if address == DDC:
            return self._ddc_answer[:length]
        if address == VIDEO_CHIP and self._registers.get(VIDEO_CHIP_SILENT[0]) == 0x0F:
            raise MonitorError("I2C read error 4 from 5b")
        if address in (VIDEO_CHIP, SCALER_DEBUG):
            return bytes([self._registers.get(self._register, 0x40)])
        if not self.video_chip_open:
            raise MonitorError("I2C read error 4 from 49")
        return self._read_flash_port(length)

    # --- normal operation

    def _answer_ddc(self, code):
        boot_byte = self.flash[0x010000]
        resources = 0x9A0000 if boot_byte & 0x10 else 0x1B0000
        high, low = {
            0xC9: self.version,
            0xCF: tuple(self.flash[resources : resources + 2]),
            0xFB: (0, 1 if boot_byte & 0x01 else 2),
            0x50: (0, 1 if boot_byte & 0x10 else 2),
        }.get(code, (0, 0))
        answer = bytes([0x6E, 0x88, 0x02, 0x00, code, 0x01, 0x00, 0xFF, high, low])
        return answer + bytes([checksum(answer, REPLY_CHECKSUM)])

    # --- flash mode

    def _write_register(self, chip, data, option):
        if data[0] != 0x10:
            return
        if option == 1:
            self._register = data[1:]
        elif len(data) > 3:
            self._registers[data[1:-1]] = data[-1]
            if chip == VIDEO_CHIP:
                self.video_chip_open = data == LAST_BYPASS_WRITE

    def _write_flash_port(self, data, option):
        if data == b"MSTAR":
            self.flash_mode = True
            self.flash_mode_lost = False
            return
        assert self.flash_mode, "flash command outside flash mode"
        if self._command_continues:
            self._command += data
            self._command_continues = option != 0x42
        elif data[0] == 0x10:
            self._command = data[1:]
            self._command_continues = option == 1
        elif data == b"\x12":
            self._execute()
            self._command = b""
        elif data == b"\x24":
            self.flash_mode = False

    def _execute(self):
        if not self._command or self.flash_mode_lost:
            return
        opcode = self._command[0]
        if opcode == 0x06:
            self._write_enabled = True
        elif opcode in (0x01, 0x02, 0x20, 0xD8):
            assert self._write_enabled, "write without write enable"
            self._write_enabled = False
            address = int.from_bytes(self._command[1:4], "big")
            if opcode in ERASE_SIZES:
                self._erase(address, ERASE_SIZES[opcode])
            elif opcode == 0x02:
                self._program(address, self._command[4:])

    def _erase(self, address, size):
        assert address % size == 0
        self.flash[address : address + size] = b"\xff" * size
        self.changed_addresses.append(address)

    def _program(self, address, data):
        assert address % 256 + len(data) <= 256, "a page would wrap around"
        for index, value in enumerate(data):
            self.flash[address + index] &= value  # programming can only clear bits
        if self.bad_page == address:
            self.flash[address] ^= 1
        self.changed_addresses.append(address)

    def _read_flash_port(self, length):
        opcode = self._command[0]
        if opcode == 0x05:
            return b"\0"
        if self.flash_mode_lost:
            return b"\xff" * length
        if opcode == 0x9F:
            return FLASH_ID
        assert opcode == 0x03, "unexpected flash command %02x" % opcode
        address = int.from_bytes(self._command[1:4], "big")
        data = bytes(self.flash[address : address + length])
        return self.on_flash_read(address, data) if self.on_flash_read else data
