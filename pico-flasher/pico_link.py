"""The serial connection to the RP2040, which runs pf.py under MicroPython."""

import glob
import os
import select
import struct
import termios
import time

# the 27GP950's own USB controller also creates a serial port, with this in its name
MONITOR_PORT = "ABC123456789"

CTRL_A, CTRL_B, CTRL_C, CTRL_D = b"\x01", b"\x02", b"\x03", b"\x04"
RAW_PROMPT = b"raw REPL; CTRL-B to exit\r\n>"

# commands of pf.py
OP_WIRES = b"W"
OP_ATTACH = b"A"
OP_DETACH = b"D"
OP_HOLD_LOW = b"H"
OP_BUSY = b"B"
OP_COMMAND = b"C"
OP_READ = b"R"
OP_ERASE = b"E"
OP_PROGRAM = b"P"
OP_QUIT = b"Q"
DONE = b"K"


class PicoError(Exception):
    """Something the user has to know about; the message says what happened."""


def find_port():
    ports = [port for port in glob.glob("/dev/cu.usbmodem*") if MONITOR_PORT not in port]
    if len(ports) != 1:
        raise PicoError(
            "need exactly one RP2040 serial port, found %s. Choose one with --port" % ports
        )
    return ports[0]


class PicoLink:
    def __init__(self, port=None):
        self._file = os.open(port or find_port(), os.O_RDWR | os.O_NOCTTY)
        attributes = termios.tcgetattr(self._file)
        attributes[0] = attributes[1] = attributes[3] = 0  # input, output, local: no translation
        attributes[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
        attributes[6][termios.VMIN] = attributes[6][termios.VTIME] = 0
        termios.tcsetattr(self._file, termios.TCSANOW, attributes)
        os.set_blocking(self._file, False)
        self._serving = False

    # --- bytes

    def write(self, data):
        remaining = memoryview(data)
        while remaining:
            if not select.select([], [self._file], [], 5)[1]:
                raise PicoError("RP2040 does not accept data")
            remaining = remaining[os.write(self._file, remaining[:4096]) :]

    def read(self, length, timeout=5) -> bytes:
        data = bytearray()
        while len(data) < length:
            if not select.select([self._file], [], [], timeout)[0]:
                raise PicoError(
                    "RP2040 answered %d of %d bytes: %r" % (len(data), length, bytes(data[-200:]))
                )
            data += os.read(self._file, min(65536, length - len(data)))
        return bytes(data)

    def read_until(self, end, timeout=5) -> bytes:
        data = b""
        while not data.endswith(end):
            data += self.read(1, timeout)
        return data

    # --- MicroPython

    def enter_raw_mode(self):
        """Stop whatever runs and switch to the mode for programs."""
        self.write(b"\r" + CTRL_C + CTRL_C)
        time.sleep(0.3)
        while select.select([self._file], [], [], 0.1)[0]:
            os.read(self._file, 4096)
        self.write(CTRL_A)
        self.read_until(RAW_PROMPT)

    def run(self, program) -> bytes:
        """Run Python code on the RP2040 and return what it prints."""
        self.write(program.encode() + CTRL_D)
        self.read_until(b"OK")
        output = self.read_until(CTRL_D)[:-1]
        error = self.read_until(CTRL_D)[:-1]
        self.read_until(b">")
        if error:
            raise PicoError(error.decode())
        return output

    def restart(self):
        self.write(CTRL_B)
        time.sleep(0.2)
        self.write(CTRL_D)

    # --- pf.py

    def start_server(self):
        self.enter_raw_mode()
        self.write(b"import pf\npf.serve()\n" + CTRL_D)
        self.read_until(b"PFOK")
        self._serving = True

    def stop_server(self):
        if self._serving:
            self._serving = False
            self.write(OP_QUIT)
            self.read_until(b">")
            self.write(CTRL_B)

    def request(self, operation, address=0, length=0, reply=1, data=b"", timeout=8) -> bytes:
        self.write(operation + struct.pack("<II", address, length) + data)
        return self.read(reply, timeout)

    def execute(self, operation, address=0, length=0, data=b""):
        """A request that is answered with "done" or a timeout of the flash chip."""
        if self.request(operation, address, length, data=data) != DONE:
            raise PicoError("flash stays busy")

    # --- operations

    def attach(self, frequency):
        """Connect the wires to the flash chip."""
        self.execute(OP_ATTACH, frequency)

    def detach(self):
        self.execute(OP_DETACH)

    def hold_low(self):
        """Pull HOLD low: the flash chip ignores the monitor's CPU, so the CPU cannot start."""
        self.execute(OP_HOLD_LOW)

    def busy_windows(self, milliseconds) -> int:
        """In how many 2 ms windows somebody else used the flash."""
        reply = self.request(OP_BUSY, milliseconds, reply=2, timeout=12)
        return struct.unpack("<H", reply)[0]

    def wire_states(self) -> bytes:
        return self.request(OP_WIRES, reply=18)

    def command(self, data, reply_length) -> bytes:
        """A flash command of at most 4 bytes."""
        packed = int.from_bytes(data, "little")
        lengths = len(data) | reply_length << 8
        return self.request(OP_COMMAND, packed, lengths, reply=reply_length)

    def read_flash(self, address, length) -> bytes:
        return self.request(OP_READ, address, length, reply=length)

    def erase(self, address, size):
        self.execute(OP_ERASE, address, size)

    def program(self, address, data):
        """At most 4096 bytes."""
        self.execute(OP_PROGRAM, address, len(data), data)
