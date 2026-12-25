"""The RP2040 with its real program pf.py, simulated hardware and a simulated flash chip."""

import importlib.util
import socket
import sys
import threading
import time
from types import ModuleType, SimpleNamespace
from unittest import mock

import pico_link
from lgmonitor.paths import REPOSITORY

PICO_FOLDER = REPOSITORY / "pico-flasher"

CS_PIN = 17
CHIP_ID = bytes.fromhex("c84018")
GPIO_INPUTS = 0xD0000004


class SimulatedChip:
    """The 16 MB flash chip on SPI."""

    def __init__(self, contents, status=(0x8C, 0x00, 0x40)):
        self.contents = bytearray(contents)
        self.status = dict(zip((0x05, 0x35, 0x15), status, strict=True))
        self.erased = []
        self.fail_after_erases = None
        self._command = bytearray()
        self._read_position = 0
        self._write_enabled = False

    def select(self, selected):
        if selected:
            self._command.clear()
            self._read_position = 0
        else:
            self._execute()

    def write(self, data):
        self._command += data

    def read(self, length):
        opcode = self._command[0]
        if opcode == 0x03:
            start = int.from_bytes(self._command[1:4], "big") + self._read_position
            self._read_position += length
            return bytes(self.contents[start : start + length])
        if opcode == 0x9F:
            return CHIP_ID[:length]
        return bytes([self.status[opcode]])

    def _execute(self):
        opcode = self._command[0] if self._command else None
        if opcode == 0x06:
            self._write_enabled = True
        if opcode not in (0x02, 0x20, 0xD8):
            return
        assert self._write_enabled, "write without write enable"
        self._write_enabled = False
        address = int.from_bytes(self._command[1:4], "big")
        if opcode == 0x02:
            data = self._command[4:]
            assert address % 256 + len(data) <= 256, "a page would wrap around"
            for index, value in enumerate(data):
                self.contents[address + index] &= value
            return
        size = 0x1000 if opcode == 0x20 else 0x10000
        assert address % size == 0
        self.contents[address : address + size] = b"\xff" * size
        self.erased.append(address)


class Hardware:
    """Stand-ins for the MicroPython modules. log: every access to a pin, SPI or a register."""

    def __init__(self, chip):
        self.chip = chip
        self.log = []
        self.busy = False
        self._samples = 0

    def modules(self):
        hardware = self

        class Pin:
            IN, OUT, PULL_UP, PULL_DOWN = "in", "out", "up", "down"

            def __init__(self, number, mode=None, pull=None, value=None):
                self.number, self.pull = number, pull
                hardware.log.append(("pin", number, mode, pull, value))

            def __call__(self, value=None):
                if value is None:
                    return 1 if self.pull == self.PULL_UP else 0
                hardware.log.append(("set", self.number, value))
                if self.number == CS_PIN:
                    hardware.chip.select(not value)
                return None

        class SPI:
            def __init__(self, number, **settings):
                pins = {k: v.number for k, v in settings.items() if isinstance(v, Pin)}
                hardware.log.append(("spi", number, sorted({**settings, **pins}.items())))

            def write(self, data):
                hardware.log.append(("write", bytes(data)))
                hardware.chip.write(bytes(data))

            def read(self, length):
                hardware.log.append(("read", length))
                return hardware.chip.read(length)

            def readinto(self, buffer):
                hardware.log.append(("read", len(buffer)))
                buffer[:] = hardware.chip.read(len(buffer))

            def deinit(self):
                hardware.log.append(("spi off",))

        class Registers:
            def __getitem__(self, address):
                assert address == GPIO_INPUTS
                hardware._samples += 1
                return 0x10000 * (hardware._samples % 2) if hardware.busy else 0

            def __setitem__(self, address, value):
                hardware.log.append(("register", address, value))

        machine = ModuleType("machine")
        machine.Pin, machine.SPI, machine.mem32 = Pin, SPI, Registers()
        micropython = ModuleType("micropython")
        micropython.kbd_intr = lambda _character: None
        micropython.native = lambda function: function
        return {"machine": machine, "micropython": micropython}


def fake_time():
    """MicroPython's time functions, without waiting."""
    clock = SimpleNamespace(now=0)

    def ticks_ms():
        clock.now += 1
        return clock.now

    return SimpleNamespace(
        ticks_ms=ticks_ms,
        ticks_diff=lambda a, b: a - b,
        sleep_ms=lambda _time: None,
        sleep_us=lambda _time: None,
    )


def load_device_program(hardware, folder=PICO_FOLDER):
    specification = importlib.util.spec_from_file_location("pf", folder / "pf.py")
    program = importlib.util.module_from_spec(specification)
    with mock.patch.dict(sys.modules, hardware.modules()):
        specification.loader.exec_module(program)
    program.time = fake_time()
    return program


class SimulatedLink(pico_link.PicoLink):
    """PicoLink, connected to pf.py in another thread instead of to a serial port."""

    def __init__(self, chip, busy=False):
        self.hardware = Hardware(chip)
        self.hardware.busy = busy
        self._program = load_device_program(self.hardware)
        self._socket, self._device = socket.socketpair()
        device = self._device
        self._socket.settimeout(10)
        stream = SimpleNamespace(buffer=device.makefile("rb"), fileno=device.fileno)
        output = device.makefile("wb", buffering=0)
        self._program.sys = SimpleNamespace(stdin=stream, stdout=SimpleNamespace(buffer=output))
        self._streams = (stream.buffer, output)
        self._thread = threading.Thread(target=self._program.serve, daemon=True)
        self._thread.start()
        assert self.read(4) == b"PFOK"

    def write(self, data):
        self._socket.sendall(data)

    def read(self, length, timeout=5):
        data = bytearray()
        end = time.time() + 30
        while len(data) < length:
            assert time.time() < end and self._thread.is_alive(), "pf.py stopped"
            data += self._socket.recv(min(1 << 20, length - len(data)))
        return bytes(data)

    def close(self):
        self.write(pico_link.OP_QUIT)
        self._thread.join(10)
        for item in (*self._streams, self._device, self._socket):
            item.close()
