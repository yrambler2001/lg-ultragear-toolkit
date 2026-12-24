#!/usr/bin/env python3
"""Read and write the monitor's 16 MB flash chip through an RP2040. Nothing is driven on the wires when no command runs.

  python3 picoflash.py install                 copy the program to the RP2040 (MicroPython must be on it)
  python3 picoflash.py wires                   is each wire connected, stuck or busy? does not drive anything
  python3 picoflash.py id                      chip ID and status, 20 times
  python3 picoflash.py read OUT [START LEN]    reads twice and compares (hex numbers)
  python3 picoflash.py boot-a --yes-write      select the original firmware in bank A (27GP95R), changes one 4 KB sector
  python3 picoflash.py write FILE [START LEN] --yes-write   writes only the 64 KB blocks that differ, then verifies
  python3 picoflash.py flash PACKAGE.zip --yes-write        27GP95R: write a package from ../usb-update to bank B and select it.
        First unplug the monitor's power, start this, plug the power in, wait 10 s, then create the file "go" here.
Options: --hz 1000000   --port /dev/cu.usbmodem...
Wires: flash 1 CS=GP17, 2 DO=GP16, 3 WP=GP20, 4 GND, 5 DI=GP19, 6 CLK=GP18, 7 HOLD=GP21
"""
import glob, os, select, struct, sys, termios, time
HERE = os.path.dirname(os.path.abspath(__file__)) + '/'
class Err(Exception): pass
class Pico:
    def __init__(s, port=None):
        p = [port] if port else [x for x in glob.glob('/dev/cu.usbmodem*') if 'ABC123456789' not in x]      # that one is the 27GP950's own USB controller
        if len(p) != 1: raise Err('need exactly one RP2040 serial port, found %s. Choose one with --port' % p)
        s.f = os.open(p[0], os.O_RDWR | os.O_NOCTTY); a = termios.tcgetattr(s.f); a[0] = a[1] = a[3] = 0; a[2] = termios.CS8 | termios.CREAD | termios.CLOCAL; a[6][termios.VMIN] = 0; a[6][termios.VTIME] = 0; termios.tcsetattr(s.f, termios.TCSANOW, a)
        os.set_blocking(s.f, False); s.live = False
    def w(s, d):
        d = memoryview(d)
        while d:
            if not select.select([], [s.f], [], 5)[1]: raise Err('RP2040 does not accept data')
            d = d[os.write(s.f, d[:4096]):]
    def r(s, n, t=5):
        o = bytearray()
        while len(o) < n:
            if not select.select([s.f], [], [], t)[0]: raise Err('RP2040 answered %d of %d bytes: %r' % (len(o), n, bytes(o[-200:])))
            o += os.read(s.f, min(65536, n - len(o)))
        return bytes(o)
    def until(s, m, t=5):
        o = b''
        while not o.endswith(m): o += s.r(1, t)
        return o
    def raw(s):
        s.w(b'\r\x03\x03'); time.sleep(.3)
        while select.select([s.f], [], [], .1)[0]: os.read(s.f, 4096)
        s.w(b'\x01'); s.until(b'raw REPL; CTRL-B to exit\r\n>')
    def ex(s, code):
        s.w(code.encode() + b'\x04'); s.until(b'OK'); out = s.until(b'\x04')[:-1]; err = s.until(b'\x04')[:-1]; s.until(b'>')
        if err: raise Err(err.decode())
        return out
    def start(s): s.raw(); s.w(b'import pf\npf.serve()\n\x04'); s.until(b'PFOK'); s.live = True
    def stop(s):
        if s.live: s.w(b'Q'); s.live = False; s.until(b'>'); s.w(b'\x02')
    def c(s, op, a=0, n=0, back=1, data=b'', t=8): s.w(op + struct.pack('<II', a, n) + data); return s.r(back, t)
    def ok(s, *a, **k):
        if s.c(*a, **k) != b'K': raise Err('flash stays busy')
    def spi(s, c, n): return s.c(b'C', int.from_bytes(c, 'little'), len(c) | n << 8, n)
def ident(p, times=20):
    ids = [p.spi(b'\x9f', 3).hex() for _ in range(times)]; st = [p.spi(bytes([c]), 1).hex() for c in (5, 0x35, 0x15)]; return ids, st
def need_chip(p):
    ids, st = ident(p)
    if set(ids) != {'c84018'}: raise Err('expected chip c84018, got %s' % sorted(set(ids)))
    return st
def readall(p, a, n):
    s = time.time(); d = p.c(b'R', a, n, n); print('read %06x-%06x in %.0f s' % (a, a + n, time.time() - s), flush=True); return d
def twice(p, a, n):
    x, y = readall(p, a, n), readall(p, a, n)
    if x != y: raise Err('two reads differ in %d bytes: lower --hz or check the wires' % sum(i != j for i, j in zip(x, y)))
    return x
def put(p, a, new, size):
    """erase and program one sector (4 KB) or block (64 KB), verify"""
    for _ in range(3):
        p.ok(b'E', a, size)
        for k in range(0, size, 4096):
            if new[k:k + 4096] != b'\xff' * 4096: p.ok(b'P', a + k, 4096, data=new[k:k + 4096])
        if p.c(b'R', a, size, size) == new: return
    raise Err('%06x cannot be verified' % a)
def quiet(p):
    p.ok(b'D'); n = struct.unpack('<H', p.c(b'B', 5000, back=2, t=12))[0]; return n
def flash(p, pkg, hz, wait, log=lambda *a: print(*a, flush=True)):
    sys.path.insert(0, HERE + '../usb-update'); import lgflash as L
    model, img, _ = L.load(pkg); stock = open(HERE + '../fw/27gp95r 1.bin', 'rb').read()      # load() also checks what the boot loader will read
    if model != '27GP95R': raise Err('only for the 27GP95R')
    log('package checked:', os.path.basename(pkg)); p.ok(b'H'); log('HOLD is low. Plug the monitor in now.'); wait(p)
    n = quiet(p)
    if n: raise Err('the CPU still uses the flash (%d active windows in 5 s); nothing written' % n)
    log('lines are quiet'); p.ok(b'A', hz); st = need_chip(p)
    # 8c = only f00000-ffffff protected (settings, keys), set by the monitor's firmware; nothing is written there
    if (int(st[0], 16) & 0x7c, int(st[1], 16) & 0x40) not in ((0, 0), (0x0c, 0)): raise Err('unexpected write protection %s; nothing written' % st)
    if twice(p, 0x11000, 0x19f000) != stock[0x11000:0x1b0000]: raise Err('bank A is not the original firmware; nothing written')
    boot = twice(p, 0x10000, 0x1000)
    if boot[0] not in (0, 1): raise Err('unexpected boot byte %02x; nothing written' % boot[0])
    if boot[0]: put(p, 0x10000, stock[0x10000:0x11000], 4096); log('boot byte 01 -> 00 while bank B is rewritten')
    log('bank A is intact and selected'); new = img[0x10000:0x1b0000]; cur = twice(p, 0x800000, 0x1a0000)
    for k in range(0, 0x1a0000, 65536):
        if cur[k:k + 65536] != new[k:k + 65536]: put(p, 0x800000 + k, new[k:k + 65536], 65536); log('%06x written and verified' % (0x800000 + k))
    if twice(p, 0x800000, 0x1a0000) != new: raise Err('bank B is wrong; the original stays selected')
    if twice(p, 0x11000, 0x19f000) != stock[0x11000:0x1b0000]: raise Err('bank A changed; do not restart, tell Claude')
    put(p, 0x10000, b'\x01' + b'\xff' * 4095, 4096); log('boot byte 00 -> 01, verified. Done: unplug the monitor for 10 seconds.')
def wait_go(p):
    end = time.time() + 1500; g = HERE + 'go'
    while not os.path.exists(g):
        if time.time() > end: raise Err('no "go" for 25 minutes; nothing written')
        p.ok(b'H'); time.sleep(1)
    os.remove(g)
def main(v):
    hz = 1000000; port = None
    if '--port' in v: i = v.index('--port'); port = v[i + 1]; del v[i:i + 2]
    if '--hz' in v: i = v.index('--hz'); hz = int(v[i + 1]); del v[i:i + 2]
    yes = '--yes-write' in v; v = [x for x in v if x != '--yes-write']
    if not v or v[0] not in ('install', 'wires', 'id', 'read', 'boot-a', 'write', 'flash'): print(__doc__); return 2
    p = Pico(port)
    if v[0] == 'install':
        p.raw()
        for n in ('pf.py', 'main.py'):
            d = open(HERE + n, 'rb').read(); p.ex("f=open('%s','wb')" % n)
            for i in range(0, len(d), 512): p.ex('f.write(%r)' % d[i:i + 512])
            p.ex('f.close()'); got = p.ex("import sys;sys.stdout.buffer.write(open('%s','rb').read())" % n)
            if got.replace(b'\r\n', b'\n') != d: raise Err('copy of %s is wrong' % n)
        p.w(b'\x02'); time.sleep(.2); p.w(b'\x04'); print('installed'); return 0
    p.start()
    try:
        if v[0] == 'wires':
            d = p.c(b'W', back=18)
            for i, n in enumerate(('DO GP16', 'CS GP17', 'CLK GP18', 'DI GP19', 'WP GP20', 'HOLD GP21')):
                a, b, c = d[i * 3:i * 3 + 3]; print('%-10s %s%s' % (n, {(0, 1): 'free (not held by anything)', (0, 0): 'held LOW', (1, 1): 'held HIGH'}.get((a, b), 'unclear'), ', BUSY: %d changes' % c if c else ''))
            return 0
        if v[0] == 'flash':
            if not yes: raise Err('nothing written: add --yes-write')
            if os.path.exists(HERE + 'go'): os.remove(HERE + 'go')
            flash(p, v[1], hz, wait_go); return 0
        p.ok(b'A', hz)
        if v[0] == 'id':
            ids, st = ident(p); print('ID', {x: ids.count(x) for x in set(ids)}, 'status', st, 'expected c84018'); return 0
        rng = lambda k, full: (int(v[k], 16), int(v[k + 1], 16)) if len(v) > k + 1 else (0, full)
        st = need_chip(p); print('chip c84018, status', st)
        if v[0] == 'read':
            if os.path.exists(v[1]): raise Err('output file exists')
            a, n = rng(2, 0x1000000); d = twice(p, a, n); open(v[1], 'wb').write(d); print('two identical reads ->', v[1]); return 0
        if int(st[0], 16) & 0x7c: raise Err('the chip is write-protected (status %s)' % st)
        if v[0] == 'boot-a':
            stock = open(HERE + '../fw/27gp95r 1.bin', 'rb').read(); old = twice(p, 0x10000, 0x1000)
            if twice(p, 0x11000, 0x19f000) != stock[0x11000:0x1b0000]: raise Err('bank A is not the original 27GP95R firmware; nothing changed')
            print('bank A is intact, boot byte %02x' % old[0])
            if old == stock[0x10000:0x11000]: print('already selected'); return 0
            if not yes: raise Err('nothing written: add --yes-write')
            put(p, 0x10000, stock[0x10000:0x11000], 4096); print('boot byte %02x -> 00, verified' % old[0]); return 0
        new = open(v[1], 'rb').read(); a, n = rng(2, len(new))
        if a % 65536 or n % 65536 or len(new) != 0x1000000: raise Err('need a 16 MB file and whole 64 KB blocks')
        cur = twice(p, a, n); todo = [x for x in range(a, a + n, 65536) if cur[x - a:x - a + 65536] != new[x:x + 65536]]; print(len(todo), 'blocks differ', ['%06x' % x for x in todo])
        if not yes: raise Err('nothing written: add --yes-write')
        for x in todo: put(p, x, new[x:x + 65536], 65536); print('%06x written and verified' % x, flush=True)
        return 0
    finally: p.stop()
if __name__ == '__main__':
    try: sys.exit(main(sys.argv[1:]))
    except Err as e: print('STOPPED:', e); sys.exit(1)
