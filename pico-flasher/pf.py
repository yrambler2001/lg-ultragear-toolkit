# Runs on the RP2040 (MicroPython). SPI flash access with all pins disconnected when idle.
import sys, select, struct, time, micropython
from machine import Pin, SPI, mem32
MISO, CS, CLK, MOSI, WP, HOLD = 16, 17, 18, 19, 20, 21
ALL = (MISO, CS, CLK, MOSI, WP, HOLD); PADS = 0x4001c004
spi = cs = None
def detach():
    global spi, cs
    if spi: spi.deinit()
    spi = cs = None
    for p in ALL: Pin(p, Pin.IN, None)
def attach(hz):
    global spi, cs
    detach(); Pin(WP, Pin.IN, Pin.PULL_UP); Pin(HOLD, Pin.IN, Pin.PULL_UP)
    cs = Pin(CS, Pin.OUT, value=1); spi = SPI(0, baudrate=hz, polarity=0, phase=0, sck=Pin(CLK), mosi=Pin(MOSI), miso=Pin(MISO))
    for p in (CS, CLK, MOSI): mem32[PADS + 4 * p] = 0x62      # 8 mA, slow edges, no pulls. 2 mA is too weak: the monitor's CPU holds CS and CLK low
    mem32[PADS + 4 * MISO] = 0x4a                             # pull-up: an unconnected wire reads ff
    time.sleep_us(50)
    for c in (b'\xff', b'\xab', b'\x66', b'\x99'): cmd(c)
    time.sleep_ms(2)
def cmd(c, n=0):
    cs(0); spi.write(c); r = spi.read(n) if n else b''; cs(1); return r
def ready(ms):
    t = time.ticks_ms()
    while cmd(b'\x05', 1)[0] & 1:
        if time.ticks_diff(time.ticks_ms(), t) > ms: return False
    return True
def wires():
    """state of each wire while disconnected: read with pull-down, with pull-up, and number of changes seen in 2000 samples"""
    detach(); o = []
    for p in ALL:
        x = Pin(p, Pin.IN, Pin.PULL_DOWN); time.sleep_ms(2); a = x(); x = Pin(p, Pin.IN, Pin.PULL_UP); time.sleep_ms(2); b = x()
        x = Pin(p, Pin.IN, None); l = x(); n = 0
        for _ in range(2000):
            v = x(); n += v != l; l = v
        o += [a, b, min(n, 255)]
    detach(); return bytes(o)
def busy(ms):
    """watch CS, CLK, DO and DI without driving anything; returns how many of the 2 ms windows had changes, at most 65535"""
    t = time.ticks_ms(); n = 0
    while time.ticks_diff(time.ticks_ms(), t) < ms: n += _scan(2000)
    return min(n, 65535)
@micropython.native
def _scan(k):
    r = mem32; a = r[0xd0000004] & 0xf0000; e = 0
    for _ in range(k): e |= a ^ (r[0xd0000004] & 0xf0000)
    return 1 if e else 0
def serve():
    i, o = sys.stdin.buffer, sys.stdout.buffer; pl = select.poll(); pl.register(sys.stdin, select.POLLIN); buf = bytearray(4096); mv = memoryview(buf)
    micropython.kbd_intr(-1)
    try:
        o.write(b'PFOK')
        while pl.poll(15000):
            c = i.read(1)
            if c == b'Q': break
            a, n = struct.unpack('<II', i.read(8))
            if c == b'W': o.write(wires())
            elif c == b'A': attach(a); o.write(b'K')
            elif c == b'D': detach(); o.write(b'K')
            elif c == b'H': detach(); Pin(HOLD, Pin.OUT, value=0); o.write(b'K')      # the flash chip ignores the CPU
            elif c == b'B': o.write(struct.pack('<H', busy(a)))
            elif c == b'C': o.write(cmd(a.to_bytes(4, 'little')[:n & 255], n >> 8))
            elif c == b'R':
                cs(0); spi.write(b'\x03' + a.to_bytes(3, 'big'))
                while n: k = min(n, 4096); spi.readinto(mv[:k]); o.write(mv[:k]); n -= k
                cs(1)
            elif c == b'E':
                cmd(b'\x06'); cmd((b'\xd8' if n == 65536 else b'\x20') + a.to_bytes(3, 'big')); o.write(b'K' if ready(5000) else b'T')
            elif c == b'P':
                i.readinto(mv[:n]); ok = True
                for k in range(0, n, 256): cmd(b'\x06'); cs(0); spi.write(b'\x02' + (a + k).to_bytes(3, 'big')); spi.write(mv[k:k + 256]); cs(1); ok = ok and ready(100)
                o.write(b'K' if ok else b'T')
    finally: detach(); micropython.kbd_intr(3)
