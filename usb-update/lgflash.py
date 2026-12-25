#!/usr/bin/env python3
"""Read or update the scaler flash of an LG 27GP950 / 27GP95R over its USB cable (macOS, no extra packages).

  python3 lgflash.py info                      ask for versions and the spare bank (normal DDC requests, safe)
  python3 lgflash.py read OUT.bin [START LEN]  read flash (hex numbers). Puts the monitor in flash mode: it needs a power cycle after
  python3 lgflash.py plan PACKAGE.zip          show what write would do, changes nothing
  python3 lgflash.py switch-old --yes-write    make the monitor start bank A (the original firmware) again; changes only the boot byte
  python3 lgflash.py rewrite PACKAGE.zip --yes-write   when bank B is running: switch-old and write in one go, one power cycle
  python3 lgflash.py write PACKAGE.zip --yes-write   write the SPARE bank, verify it, then switch to it

Same protocol as LG OnScreen Control 7.39. write refuses anything except: matching model, bank A running, bank B spare.
It never writes 000000-010000, and touches 010000 (the boot byte) only after every block was verified.
"""
import ctypes as C, os, random, struct, subprocess, sys, tempfile, time, zlib
VID, PIDS, PAGE = 0x043e, {0x9a39: '27GP95R', 0x9a8a: '27GP950'}, 0xff00      # (the 27GP950 has a second interface, page ff01, not used)
MODELS = {(4, 7): ('27GP950', '2.0c'), (4, 2): ('27GP95R', '1.00'),
          **{(4, v): ('27GP950', '2.0c') for v in range(8, 12)}, **{(4, v): ('27GP95R', '1.00') for v in range(12, 16)}}   # versions of our earlier builds; now they report the original version
BLOCK, NBLOCKS, BANK_B, BOOT = 0x10000, 26, 0x800000, 0x10000
class Err(Exception): pass

def pick(ids, model=None):
    """index of the monitor to use, ids = USB product numbers of the connected ones"""
    k = [n for n, p in enumerate(ids) if model in (None, PIDS[p])]; have = ' and '.join(PIDS[p] for p in ids) or 'none'
    if not k: raise Err('no %s "LG Monitor Controls" USB device found (connected: %s)' % (model or 'suitable', have))
    if len(k) > 1: raise Err('more than one monitor on USB (%s): ' % have + ('unplug one' if model else 'say which model, or unplug one'))
    return k[0]
class Hid:
    """LG's USB HID to I2C bridge."""
    def __init__(self, model=None):
        k = C.CDLL('/System/Library/Frameworks/IOKit.framework/IOKit'); f = C.CDLL('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation')
        self.k, self.f = k, f; V, U, L = C.c_void_p, C.c_uint32, C.c_long
        def s(fn, r, *a): fn.restype = r; fn.argtypes = a
        s(k.IOHIDManagerCreate, V, V, U); s(k.IOHIDManagerSetDeviceMatching, None, V, V); s(k.IOHIDManagerCopyDevices, V, V)
        s(k.IOHIDDeviceGetProperty, V, V, V); s(k.IOHIDDeviceOpen, C.c_int, V, U); s(k.IOHIDDeviceSetReport, C.c_int, V, C.c_int, L, V, L)
        self.CB = C.CFUNCTYPE(None, V, C.c_int, V, C.c_int, U, C.POINTER(C.c_uint8), L)
        s(k.IOHIDDeviceRegisterInputReportCallback, None, V, V, L, self.CB, V); s(k.IOHIDDeviceScheduleWithRunLoop, None, V, V, V)
        s(f.CFSetGetCount, L, V); s(f.CFSetGetValues, None, V, V); s(f.CFStringCreateWithCString, V, V, C.c_char_p, U)
        s(f.CFNumberGetValue, C.c_bool, V, L, V); s(f.CFRunLoopGetCurrent, V); s(f.CFRunLoopRunInMode, C.c_int, V, C.c_double, C.c_bool)
        m = k.IOHIDManagerCreate(None, 0); k.IOHIDManagerSetDeviceMatching(m, None); st = k.IOHIDManagerCopyDevices(m); found = []
        if st:
            n = f.CFSetGetCount(st); a = (V * n)(); f.CFSetGetValues(st, a)
            found = [d for d in a if self._num(d, b'VendorID') == VID and self._num(d, b'ProductID') in PIDS and self._num(d, b'PrimaryUsagePage') == PAGE]
        self.d = found[pick([self._num(d, b'ProductID') for d in found], model)]; r = k.IOHIDDeviceOpen(self.d, 0)
        if r: raise Err('cannot open the USB device (0x%08x)' % (r & 0xffffffff))
        self.q = []; self.buf = (C.c_uint8 * 64)(); self.cb = self.CB(lambda c, res, sd, t, i, p, n: self.q.append(bytes(p[:n])))
        self.mode = V.in_dll(f, 'kCFRunLoopDefaultMode'); k.IOHIDDeviceRegisterInputReportCallback(self.d, self.buf, 64, self.cb, None)
        k.IOHIDDeviceScheduleWithRunLoop(self.d, f.CFRunLoopGetCurrent(), self.mode)
        self.sess, self.tid = random.randrange(256), 0; self.mgr = m
    def _num(self, d, key):
        p = self.k.IOHIDDeviceGetProperty(d, self.f.CFStringCreateWithCString(None, key, 0x08000100)); v = C.c_int32()
        return v.value if p and self.f.CFNumberGetValue(p, 3, C.byref(v)) else None
    def _send(self, req, addr, n, opt, data=b''):
        self.tid = (self.tid + 1) & 255
        p = bytes([8, self.tid, self.sess, req]) + struct.pack('<I', n | opt << 16 | addr << 24) + data; p = p.ljust(64, b'\0')
        r = self.k.IOHIDDeviceSetReport(self.d, 1, 0, C.create_string_buffer(p, 64), 64)
        if r: raise Err('USB send failed (0x%08x)' % (r & 0xffffffff))
    def write(self, addr, data, opt=3):
        assert len(data) <= 56; self._send(3, addr, len(data), opt, bytes(data))
    def read(self, addr, n):
        assert n <= 56; self.q.clear(); self._send(4, addr, n, 0x0b); end = time.time() + .6
        while time.time() < end:
            self.f.CFRunLoopRunInMode(self.mode, .02, True)
            while self.q:
                r = self.q.pop(0)
                if r[1] == self.tid:
                    if r[3]: raise Err('I2C read error %d from %02x' % (r[3], addr))
                    if r[0] - 4 != n: raise Err('short I2C read: %d of %d' % (r[0] - 4, n))
                    return r[4:4 + n]
        raise Err('no answer from the USB bridge')

def has_light(m):
    """does it run the patch with our DDC commands? Its answer to E1 has the maximum 10000; without them the command is unknown"""
    m.vcp(0xE1); return m.top == 10000
class Monitor:
    def __init__(self, bus, sleep=time.sleep): self.b, self.sleep, self.isp, self.trace = bus, sleep, False, []
    # --- normal DDC/CI Get
    def vcp(self, code):
        q = bytes([0x51, 0x82, 1, code]); c = 0x6e
        for x in q: c ^= x
        last = ''
        for t in range(4):
            self.b.write(0x37, q + bytes([c])); self.sleep(.25 + .25 * t)
            try: r = self.b.read(0x37, 11)
            except Err as e: last = str(e); continue
            x = 0x50
            for y in r[:10]: x ^= y
            if x == r[10] and r[2] == 2 and r[4] == code: self.top = r[6] << 8 | r[7]; return r[8], r[9]
            last = r.hex(); self.sleep(.3)
        raise Err('no valid answer to DDC request %02X (%s)' % (code, last))
    def info(self):
        v, r, b, s = self.vcp(0xC9), self.vcp(0xCF), self.vcp(0xFB), self.vcp(0x50)
        m = MODELS.get(v)
        return dict(version=v, model=m and m[0], res='%x.%02x' % r, res_expected=m and m[1], spare_bank=b[1], spare_res=s[1])
    # --- flash mode
    def _seq(self, a, bs):
        for x in bs: self.b.write(a, [x])
    def _reg(self, a): self.b.write(0x59, [0x10, *a], 1); return self.b.read(0x59, 1)[0]
    def bypass(self):
        """Let flash commands through the video chip (0x5b). LG's app does this for the 27GP950 and 27GP95R."""
        b = self.b; w = lambda r, v: b.write(0x5b, [0x10, *r, v])
        def g(r): b.write(0x5b, [0x10, *r], 1); return b.read(0x5b, 1)[0]
        b.write(0x5b, [0x45]); b.write(0x5b, b'SERDB'); self._seq(0x5b, [0x80, 0x82, 0x85, 0x53, 0x7f, 0x35, 0x71])
        r = [0, 0x10, 0x1e, 0x29]; w(r, g(r) & 0xfe)
        b.write(0x5b, b'SERDB'); self._seq(0x5b, [0x81, 0x83, 0x84, 0x53, 0x7f, 0x35, 0x71])
        for r, v, check in ((0x33f, 0x11, 1), (0x4ba, 0x0f, 1), (0x412, 0, 1), (0x4b8, 0x20, 0), (0x4b9, 0x20, 0), (0x4b4, 1, 0), (0x4b5, 0xfe, 0), (0x4b6, 0, 1), (0x4b7, 0xe0, 1)):
            r = [0, 0, r >> 8, r & 255]; w(r, v)
            if check:
                try: x = '%02x' % g(r)
                except Err as e: x = str(e)     # LG's app ignores errors here: the chip stops answering once it is bypassed
                self.trace.append('%02x%02x<-%02x read %s' % (r[2], r[3], v, x))
    def enter(self):
        b = self.b; self.isp = True; self.bypass()
        b.write(0x59, b'SERDB'); b.write(0x59, [0x10, 0xc0, 0xc1, 0x53]); b.write(0x59, [0x10, 0x1f, 0xc1, 0x53])
        self._seq(0x59, [0x80, 0x82, 0x84, 0x51, 0x7f, 0x37, 0x61, 0x35, 0x71])
        b.write(0x59, [0x10, 4, 0x26, self._reg([4, 0x26]) | 1]); b.write(0x59, [0x10, 4, 0x28, self._reg([4, 0x28]) & 0xfe]); self._seq(0x59, [0x34, 0x45])
        b.write(0x59, b'SERDB'); b.write(0x59, [0x10, 0xc0, 0xc1, 0x53]); b.write(0x59, [0x10, 0x1f, 0xc1, 0x53])
        self._seq(0x59, [0x80, 0x82, 0x85, 0x53, 0x7f, 0x35, 0x71])
        r = [0, 0x10, 0x0f, 0xd7]; b.write(0x59, [0x10, *r, self._reg(r) | 0x80])
        b.write(0x49, b'MSTAR'); self.sleep(.1); b.write(0x49, b'MSTAR'); self.sleep(.05)
        for t in range(5):
            try: self.ready(); j = self.cmd([0x9f], 3); break
            except Err as e:
                self.trace.append('flash: %s' % e); self.sleep(.05)
                if t == 4: raise
        self.jedec = j
        if j not in (bytes.fromhex('ef4018'), bytes.fromhex('c84018')): raise Err('unexpected flash chip id ' + j.hex())
    def leave(self):
        if not self.isp: return
        b = self.b; b.write(0x59, [0x10, 4, 0x26, self._reg([4, 0x26]) & 0xfe])
        b.write(0x59, [0x10, 0xc0, 0xc1, 0xff]); b.write(0x59, [0x10, 0x1f, 0xc1, 0xff]); b.write(0x59, [0x45]); b.write(0x49, [0x24]); self.isp = False
    def cmd(self, c, n=0):
        self.b.write(0x49, [0x10, *c]); r = b''
        if n: self.b.write(0x49, [0x11]); r = self.b.read(0x49, n)
        self.b.write(0x49, [0x12]); return r
    def ready(self, tries=400):
        for _ in range(tries):
            if not self.cmd([5], 1)[0] & 1: return
            self.sleep(.01)
        raise Err('flash stays busy')
    def rd(self, a, n): return self.cmd([3, a >> 16, a >> 8 & 255, a & 255], n)
    def rdsafe(self, a, n):
        for _ in range(5):
            x = self.rd(a, n)
            if x == self.rd(a, n): return x
        raise Err('unstable reads at %06x' % a)
    def read_range(self, a, n, prog=lambda d, t: None):
        o = bytearray()
        while len(o) < n:
            o += self.rd(a + len(o), min(56, n - len(o))); prog(len(o), n)
        return bytes(o)
    def _wren(self): self.cmd([6]); self.sleep(.001)
    def _guard(self, a, boot):
        if boot: assert a == BOOT
        else: assert BANK_B <= a < BANK_B + NBLOCKS * BLOCK
    def unprotect(self): self._wren(); self.cmd([1, 0]); self.ready()
    def erase(self, a, boot=False):
        self._guard(a, boot); self._wren(); self.cmd([0x20 if boot else 0xd8, a >> 16, a >> 8 & 255, a & 255]); self.ready()
    def page(self, a, d):
        self._guard(a, False); assert len(d) == 256 and a & 255 == 0; self._wren()
        self.b.write(0x49, bytes([0x10, 2, a >> 16, a >> 8 & 255, 0]) + d[:50], 1)
        for i in (50, 105, 160): self.b.write(0x49, d[i:i + 55], 0x40)
        self.b.write(0x49, d[215:], 0x42); self.b.write(0x49, [0x12]); self.ready()
    def boot_byte(self, v): self.erase(BOOT, True); self._wren(); self.cmd([2, 1, 0, 0, v]); self.ready()

def crc(b, c=0):
    for x in b: c = (c << 8 & 0xffffffff) ^ T[c >> 24 ^ x]
    return c
T = []
for _i in range(256):
    _c = _i << 24
    for _ in range(8): _c = (_c << 1 ^ 0x4c11db7) & 0xffffffff if _c >> 31 else _c << 1
    T.append(_c)

def load(path):
    """returns model, image, res. The zip password is derived from the model name, as in LG's app."""
    name = os.path.basename(path); model = next((m for m, _ in MODELS.values() if '_%s_' % m in name), None)
    if not model: raise Err('cannot tell the model from the file name')
    return load_as(path, model)
def load_as(path, model):
    with tempfile.TemporaryDirectory() as t:
        if subprocess.run(['/usr/bin/unzip', '-q', '-P', model + '!LGdasusodkug!@#', path, '-d', t]).returncode: raise Err('cannot open the package')
        x = open(t + '/images.txt').read().split('\n'); img = next(l[4:].strip() for l in x if l.startswith('img=') and '/Scaler/' in l)
        res = next(l[4:].strip() for l in x if l.startswith('res=')); d = open(t + '/' + img, 'rb').read()
    check(d, model); return model, d, res
def app(d): return zlib.decompressobj(-15).decompress(d[0x34880:struct.unpack_from('<I', d, 0x1100c)[0]])
def check(d, model):
    h = struct.unpack_from('<9I', d, 0x11000)
    if len(d) != h[8] + 4 or not 0x34880 < h[3] < 0x1b0000: raise Err('unexpected image layout')
    if crc(d) or crc(d[h[0]:h[3]]) != h[5]: raise Err('image checksum is wrong')
    # the boot loader takes the packed size from the stub and reads the unpacked size at end - 6; a wrong value = no start
    s = struct.unpack_from('<I', d, h[0] + 0x114a)[0]; n = struct.unpack_from('<I', d, h[3] - 6)[0]
    if d[h[0] + 0x1147:h[0] + 0x114a] != b'\xbe\xad\xde' or h[0] + s != h[3] or n != len(app(d)): raise Err('the boot loader could not unpack this image: it reads size %d, real size %d' % (n, len(app(d))))
    a, o = app(d), {'27GP950': 0x21e030, '27GP95R': 0x21c030}[model]; c = struct.unpack_from('<4H', a, o)
    if struct.unpack_from('<4H', a, o - 8) != (57, 57, 29, 14): raise Err('this image is not for the ' + model)
    # the panel's own table, copied over the general one at every start
    if struct.unpack_from('<4H', a, o - 0x15c) != (63, 63, 13, 2): raise Err('panel table not found')
    for i in range(6):
        p = struct.unpack_from('<4H', a, o - 0x154 + 8 * i)
        if not 0 < p[0] < p[1] < p[2] < p[3] <= (109, 255, 109, 189, 189, 189)[i]: raise Err('unsafe brightness curve %s' % (p,))
    if not 0 < c[0] < c[1] < c[2] < c[3] <= 4095: raise Err('unsafe brightness curve %s' % (c,))
    return struct.unpack_from('<H', a, o - 0x154)[0]
def gate(i, model, res, spare=2):
    if i['model'] != model: raise Err('package is for %s, monitor is %s' % (model, i['model']))
    if i['res'] != res or res != i['res_expected']: raise Err('resource version differs')
    if i['spare_bank'] != spare: raise Err('bank B is not the spare bank; updating bank A is not safe' if spare == 2 else 'bank B is not the active bank; use write')
    return 1 | (0x10 if i['spare_res'] == 1 else 0)

def flash(m, img, tag, log=print, before=None):
    """m is in flash mode. Raises before the boot byte is touched if anything is wrong."""
    old = m.rdsafe(BOOT, 1)[0]
    if old & 0xf: raise Err('boot byte is %02x, bank A is not the active bank' % old)
    if (old & 0x10) != (tag & 0x10): raise Err('boot byte %02x does not match the resource bank' % old)
    if m.rdsafe(BOOT + 0x1000, 32) == img[0x11000:0x11020] : log('note: bank A already holds this same firmware')
    if before: before()
    m.unprotect()
    for n in range(NBLOCKS):
        a, src = BANK_B + n * BLOCK, bytearray(img[BLOCK * (n + 1):BLOCK * (n + 2)])
        for t in range(3):
            m.erase(a)
            for p in range(0, BLOCK, 256):
                if src[p:p + 256] != b'\xff' * 256: m.page(a + p, bytes(src[p:p + 256]))
            if m.read_range(a, BLOCK) == src: break
            log('block %06x differs, trying again' % a)
        else: raise Err('block %06x cannot be verified; boot byte NOT changed, the old firmware stays active' % a)
        log('block %2d/%d  %06x  written and verified' % (n + 1, NBLOCKS, a))
    for t in range(5):
        m.boot_byte(tag)
        if m.rdsafe(BOOT, 1)[0] == tag: log('boot byte %02x -> %02x' % (old, tag)); return
    raise Err('BOOT BYTE NOT CONFIRMED. Do not switch the monitor off')

def switch_old(m, log=print):
    old = m.rdsafe(BOOT, 1)[0]
    if old not in (0x01, 0x11): raise Err('boot byte is %02x, bank B is not active' % old)
    h = struct.unpack('<9I', m.rdsafe(0x11000, 36)); log('checking the old program in bank A (about 4 minutes)')
    if h[0] != 0x31080 or not 0x34880 < h[3] < 0x1b0000: raise Err('bank A has no valid header')
    if crc(m.read_range(h[0], h[3] - h[0])) != h[5]: raise Err('bank A program checksum is wrong; nothing changed')
    log('bank A checksum OK'); new = old & 0xf0
    for t in range(5):
        m.boot_byte(new)
        if m.rdsafe(BOOT, 1)[0] == new: log('boot byte %02x -> %02x' % (old, new)); return
    raise Err('BOOT BYTE NOT CONFIRMED. Do not switch the monitor off')

def rewrite(m, img, tag, log=print):
    """Bank B is running. The boot byte points to the checked bank A before bank B is touched, so an interruption leaves the original."""
    old = m.rdsafe(BOOT, 1)[0]
    if old != tag: raise Err('boot byte is %02x, expected %02x' % (old, tag))
    switch_old(m, log); flash(m, img, tag, log)

def show(i): print('model %(model)s, version %(version)s, resources %(res)s, spare bank %(spare_bank)d, spare resources %(spare_res)d' % i)
def main(a):
    if not a or a[0] not in ('info', 'read', 'plan', 'write', 'rewrite', 'switch-old'): print(__doc__); return 2
    if a[0] in ('plan', 'write', 'rewrite'): model, img, res = load(a[1]); print('package: %s, 0%% level %d, checksums OK' % (model, check(img, model)))
    m = Monitor(Hid()); i = m.info(); show(i)
    if a[0] == 'info': return 0
    if a[0] == 'switch-old':
        if not i['model'] or i['spare_bank'] != 1: raise Err('bank B is not the active bank')
        if '--yes-write' not in a: raise Err('nothing written: add --yes-write')
        try: m.enter(); switch_old(m)
        finally: m.leave()
        print('Done. Unplug the monitor from power for 10 seconds.'); return 0
    if a[0] == 'read':
        s, n = (int(a[2], 16), int(a[3], 16)) if len(a) > 3 else (0, 0x1000000)
        if not i['model']: raise Err('unknown monitor')
        if os.path.exists(a[1]): raise Err('output file exists')
        t0 = time.time(); lp = [0]
        def pr(d, t):
            if time.time() - lp[0] > 2: lp[0] = time.time(); print('\r%5.1f%%  %.1f KB/s ' % (100 * d / t, d / 1024 / (time.time() - t0)), end='', flush=True)
        try: m.enter(); print('flash chip', m.jedec.hex()); t0 = time.time(); d = m.read_range(s, n, pr)
        finally: m.leave()
        open(a[1], 'wb').write(d); print('\nread %d bytes in %.0f s -> %s' % (n, time.time() - t0, a[1])); return 0
    if a[0] == 'rewrite':
        tag = gate(i, model, res, 1); print('will check bank A, set the boot byte to bank A, write and verify bank B, then set the boot byte to %02x' % tag)
        if '--yes-write' not in a: raise Err('nothing written: add --yes-write')
        try: m.enter(); rewrite(m, img, tag)
        finally: m.leave()
        print('Done. Unplug the monitor from power for 10 seconds.'); return 0
    tag = gate(i, model, res); print('will write %06x-%06x (spare bank B), verify it, then set the boot byte to %02x' % (BANK_B, BANK_B + NBLOCKS * BLOCK, tag))
    if a[0] == 'plan': return 0
    if '--yes-write' not in a: raise Err('nothing written: add --yes-write')
    try: m.enter(); flash(m, img, tag)
    finally: m.leave()
    print('Done. Unplug the monitor from power for 10 seconds.'); return 0
if __name__ == '__main__':
    try: sys.exit(main(sys.argv[1:]))
    except Err as e: print('STOPPED:', e); sys.exit(1)
