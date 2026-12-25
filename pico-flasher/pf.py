"""Runs on the RP2040 (MicroPython): access to the SPI flash chip.

All wires are disconnected while no command runs. picoflash.py on the Mac copies this file here, and
talks to serve(): one letter, two 32-bit numbers a and n, sometimes data.
"""

import micropython
import select
import struct
import sys
import time
from machine import SPI, Pin, mem32

MISO, CS, CLK, MOSI, WP, HOLD = 16, 17, 18, 19, 20, 21
ALL_PINS = (MISO, CS, CLK, MOSI, WP, HOLD)

PADS = 0x4001C004  # settings of GP0, 4 bytes per pin
# 8 mA, slow edges, no pulls. 2 mA is too weak: the monitor's CPU holds CS and CLK low
PAD_OUTPUT = 0x62
PAD_INPUT_PULL_UP = 0x4A  # an unconnected wire reads ff
GPIO_INPUTS = 0xD0000004
WATCHED_PINS = 0xF0000  # GP16 to GP19

CMD_PROGRAM = b"\x02"
CMD_READ = b"\x03"
CMD_READ_STATUS = b"\x05"
CMD_WRITE_ENABLE = b"\x06"
CMD_ERASE_4K = b"\x20"
CMD_ERASE_64K = b"\xd8"
# leave a continuous read, wake up, reset
CMDS_WAKE_UP = (b"\xff", b"\xab", b"\x66", b"\x99")

PAGE = 256
IDLE_TIMEOUT_MS = 15000
DONE, TIMEOUT = b"K", b"T"

spi = None
cs = None


def detach():
    """Disconnect from the flash chip: all pins are inputs without pulls."""
    global spi, cs
    if spi:
        spi.deinit()
    spi = cs = None
    for pin in ALL_PINS:
        Pin(pin, Pin.IN, None)


def attach(frequency):
    global spi, cs
    detach()
    Pin(WP, Pin.IN, Pin.PULL_UP)
    Pin(HOLD, Pin.IN, Pin.PULL_UP)
    cs = Pin(CS, Pin.OUT, value=1)
    spi = SPI(
        0,
        baudrate=frequency,
        polarity=0,
        phase=0,
        sck=Pin(CLK),
        mosi=Pin(MOSI),
        miso=Pin(MISO),
    )
    for pin in (CS, CLK, MOSI):
        mem32[PADS + 4 * pin] = PAD_OUTPUT
    mem32[PADS + 4 * MISO] = PAD_INPUT_PULL_UP
    time.sleep_us(50)
    for wake_up in CMDS_WAKE_UP:
        command(wake_up)
    time.sleep_ms(2)


def command(data, reply_length=0):
    cs(0)
    spi.write(data)
    reply = spi.read(reply_length) if reply_length else b""
    cs(1)
    return reply


def wait_until_ready(milliseconds):
    start = time.ticks_ms()
    while command(CMD_READ_STATUS, 1)[0] & 1:
        if time.ticks_diff(time.ticks_ms(), start) > milliseconds:
            return False
    return True


def read_wires():
    """3 bytes per wire: value with a pull-down, with a pull-up, and changes in 2000 samples."""
    detach()
    result = []
    for number in ALL_PINS:
        pin = Pin(number, Pin.IN, Pin.PULL_DOWN)
        time.sleep_ms(2)
        pulled_down = pin()
        pin = Pin(number, Pin.IN, Pin.PULL_UP)
        time.sleep_ms(2)
        pulled_up = pin()
        pin = Pin(number, Pin.IN, None)
        last = pin()
        changes = 0
        for _ in range(2000):
            value = pin()
            changes += value != last
            last = value
        result += [pulled_down, pulled_up, min(changes, 255)]
    detach()
    return bytes(result)


def count_busy_windows(milliseconds):
    """Watch CS, CLK, DO and DI without driving them: 2 ms windows with changes, at most 65535."""
    start = time.ticks_ms()
    count = 0
    while time.ticks_diff(time.ticks_ms(), start) < milliseconds:
        count += _has_changes(2000)
    return min(count, 65535)


@micropython.native
def _has_changes(samples):
    memory = mem32
    first = memory[GPIO_INPUTS] & WATCHED_PINS
    changes = 0
    for _ in range(samples):
        changes |= first ^ (memory[GPIO_INPUTS] & WATCHED_PINS)
    return 1 if changes else 0


def send_flash(output, buffer, address, length):
    cs(0)
    spi.write(CMD_READ + address.to_bytes(3, "big"))
    while length:
        size = min(length, len(buffer))
        spi.readinto(buffer[:size])
        output.write(buffer[:size])
        length -= size
    cs(1)


def erase(address, size):
    command(CMD_WRITE_ENABLE)
    opcode = CMD_ERASE_64K if size == 65536 else CMD_ERASE_4K
    command(opcode + address.to_bytes(3, "big"))
    return wait_until_ready(5000)


def program(address, data):
    ok = True
    for offset in range(0, len(data), PAGE):
        command(CMD_WRITE_ENABLE)
        cs(0)
        spi.write(CMD_PROGRAM + (address + offset).to_bytes(3, "big"))
        spi.write(data[offset : offset + PAGE])
        cs(1)
        ok = ok and wait_until_ready(100)
    return ok


def handle(operation, a, n, source, output, buffer):
    if operation == b"W":
        output.write(read_wires())
    elif operation == b"A":
        attach(a)
        output.write(DONE)
    elif operation == b"D":
        detach()
        output.write(DONE)
    elif operation == b"H":  # the flash chip ignores the CPU
        detach()
        Pin(HOLD, Pin.OUT, value=0)
        output.write(DONE)
    elif operation == b"B":
        output.write(struct.pack("<H", count_busy_windows(a)))
    elif operation == b"C":  # n: length of the command, and of the answer x 256
        output.write(command(a.to_bytes(4, "little")[: n & 255], n >> 8))
    elif operation == b"R":
        send_flash(output, buffer, a, n)
    elif operation == b"E":
        output.write(DONE if erase(a, n) else TIMEOUT)
    elif operation == b"P":
        source.readinto(buffer[:n])
        output.write(DONE if program(a, buffer[:n]) else TIMEOUT)


def serve():
    """Answers requests until "Q", or until nothing arrives for 15 seconds."""
    source, output = sys.stdin.buffer, sys.stdout.buffer
    poll = select.poll()
    poll.register(sys.stdin, select.POLLIN)
    buffer = memoryview(bytearray(4096))
    micropython.kbd_intr(-1)  # Ctrl-C is a normal byte now
    try:
        output.write(b"PFOK")
        while poll.poll(IDLE_TIMEOUT_MS):
            operation = source.read(1)
            if operation == b"Q":
                break
            a, n = struct.unpack("<II", source.read(8))
            handle(operation, a, n, source, output, buffer)
    finally:
        detach()
        micropython.kbd_intr(3)
