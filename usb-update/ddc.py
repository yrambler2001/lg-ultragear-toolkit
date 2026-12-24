#!/usr/bin/env python3
"""Talk to the LG monitors with normal DDC/CI over the video cable (Apple Silicon Mac). No USB cable needed.

  python3 ddc.py                       show model, firmware version, banks and brightness of every monitor
  python3 ddc.py brightness 27GP95R 0  set brightness (0-100) on that model
  python3 ddc.py light 27GP95R 1.5     light in % of the original minimum, 0.4 to 545 (original maximum); 0 = dark, "off" = back to normal brightness. The monitor fades by itself.
  python3 ddc.py pair 27GP95R 20 7     the two raw numbers: backlight level (20-255) and LED current (0-255, 0 = dark).
                                       At once, can flash for 20 ms
light and pair need the FADE firmware (patch.py --cmd). While active, the monitor's own brightness has no effect.
The setting is forgotten when the monitor loses power.
"""
import ctypes as C, sys, time
import lgflash as L
PAIR, LIGHT, TOP = 0xE0, 0xE1, 109 * 255      # our own DDC commands. The firmware ignores more than TOP (original SDR maximum)
io = C.CDLL('/System/Library/Frameworks/IOKit.framework/IOKit'); cf = C.CDLL('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation'); V, U = C.c_void_p, C.c_uint32
for f, r, *a in ((io.IOServiceMatching, V, C.c_char_p), (io.IOServiceGetMatchingServices, C.c_int, U, V, C.POINTER(U)), (io.IOIteratorNext, U, U), (io.IORegistryEntryCreateCFProperty, V, U, V, V, U),
                 (io.IOAVServiceCreateWithService, V, V, U), (io.IOAVServiceReadI2C, C.c_int, V, U, U, V, U), (io.IOAVServiceWriteI2C, C.c_int, V, U, U, V, U),
                 (cf.CFStringCreateWithCString, V, V, C.c_char_p, U), (cf.CFStringGetCString, C.c_bool, V, C.c_char_p, C.c_long, U)): f.restype, f.argtypes = r, a
class AV:
    """same write/read interface as the USB bridge in lgflash.py"""
    def __init__(s, svc): s.svc = svc
    def write(s, a, d, opt=3):
        s.a = io.IOAVServiceCreateWithService(None, s.svc); d = bytes(d[1:])
        for _ in range(2): io.IOAVServiceWriteI2C(s.a, 0x37, 0x51, C.create_string_buffer(d, len(d)), len(d)); time.sleep(.02)   # sent twice, once is often ignored
    def read(s, a, n):
        b = C.create_string_buffer(n)
        if io.IOAVServiceReadI2C(s.a, 0x37, 0x51, b, n): raise L.Err('DDC read failed')
        return b.raw
def monitors():
    it = U(); io.IOServiceGetMatchingServices(0, io.IOServiceMatching(b'DCPAVServiceProxy'), C.byref(it)); k = cf.CFStringCreateWithCString(None, b'Location', 0x08000100)
    while True:
        s = io.IOIteratorNext(it)
        if not s: return
        p = io.IORegistryEntryCreateCFProperty(s, k, None, 0); b = C.create_string_buffer(64)
        if p and cf.CFStringGetCString(p, b, 64, 0x08000100) and b.value == b'External': yield L.Monitor(AV(s))
HAS_CMD = {(4, 14), (4, 11), (4, 15), (4, 8)}; NO_DARK = {(4, 15), (4, 8)}       # the first fade version: light command 1 means 0.4%, not dark
def send(m, code, v, wait=.2):
    q = bytes([0x51, 0x84, 3, code, v >> 8, v & 255]); c = 0x6e
    for x in q: c ^= x
    m.b.write(0x37, q + bytes([c])); time.sleep(wait)
def set_brightness(m, v):
    if not 0 <= v <= 100: raise L.Err('brightness is 0-100')
    send(m, 0x10, v)
def put(m, code, v):
    """send, read back, repeat if the message got lost"""
    for t in range(4):
        send(m, code, v, .05); r = quick(m, code)
        if r[0] << 8 | r[1] == v: return
    raise L.Err('the monitor reports %d instead of %d' % (r[0] << 8 | r[1], v))
def set_pair(m, l, n):
    """level and LED current at once, without a fade; (0, 0) = normal brightness"""
    if (l, n) != (0, 0) and not (20 <= l <= 255 and 0 <= n <= 255 and l * n <= TOP): raise L.Err('level 20-255, current 0-255, level x current at most %d' % TOP)
    put(m, PAIR, l << 8 | n)
def set_dark(m, limit=6):
    if tuple(quick(m, 0xC9)) not in NO_DARK: put(m, LIGHT, 1); return 0      # the monitor does it all
    # first fade version: fade to the lowest light, then LED current 0
    l, n = quick(m, PAIR)
    if l and n == 0: return 0                                               # dark already
    if l or quick(m, 0x10)[1]:                                              # not when normal brightness is 0: that is dark, it would light up first
        put(m, LIGHT, 20); end = time.time() + limit
        while tuple(quick(m, PAIR)) != (20, 1):
            if time.time() > end: raise L.Err('the monitor did not finish the fade')
            time.sleep(.05)
    set_pair(m, 20, 0); return 0
def set_light(m, pct):
    """the monitor fades to pct % of the original minimum by itself; 0 = dark, None = fade back to normal brightness"""
    if pct == 0: return set_dark(m)
    if pct is not None and not .39 <= pct <= 545: raise L.Err('light is 0 (dark) or 0.4 to 545 (% of the original minimum)')
    v = 0 if pct is None else min(TOP, max(20, round(pct * 51))); put(m, LIGHT, v); return v / 51
def quick(m, code):
    """read with short waits; the normal waits only if that fails"""
    old, m.sleep = m.sleep, lambda t: time.sleep(t / 4)
    try: return m.vcp(code)
    except L.Err: pass
    finally: m.sleep = old
    return m.vcp(code)
def main(a):
    n = 0
    for m in monitors():
        try:
            if a: v = quick(m, 0xC9); i = dict(version=v, model=(L.MODELS.get(v) or [None])[0])      # only what is needed
            else: i = m.info()
        except L.Err as e: print('external monitor without a usable answer:', e); continue
        if not a:
            L.show(i); print('  brightness', m.vcp(0x10)[1])
            if i['version'] in HAS_CMD: p, t = m.vcp(PAIR), m.vcp(LIGHT); print('  own control: ' + ('level %d, LED current %d' % p + (', set to %.2f%%' % ((t[0] << 8 | t[1]) / 51) if any(t) else '') if p[0] else 'off'))
        elif i['model'] != a[1]: continue
        elif a[0] == 'brightness': set_brightness(m, int(a[2])); print(a[1], 'brightness', m.vcp(0x10)[1])
        else:
            if i['version'] not in HAS_CMD: raise L.Err('%s runs %d.%02d, this needs the FADE firmware' % (a[1], *i['version']))
            if a[0] == 'pair': set_pair(m, int(a[2]), int(a[3])); print(a[1], 'level %s, current %s' % (a[2], a[3]))
            elif a[2] == 'off': set_light(m, None); print(a[1], 'normal brightness')
            else: x = set_light(m, float(a[2])); print(a[1], 'light %.2f%% of the original minimum' % x if x else 'dark. Light again: ddc.py light %s off' % a[1])
        n += 1
    if not n: raise L.Err('no matching monitor')
if __name__ == '__main__':
    a = sys.argv[1:]
    try:
        if a and not (a[0] in ('brightness', 'light', 'pair') and len(a) == (4 if a[0] == 'pair' else 3)): raise ValueError
        if a and a[2] != 'off': [float(x) if a[0] == 'light' else int(x) for x in a[2:]]
        if a and a[0] == 'brightness': int(a[2])
    except ValueError: print(__doc__); sys.exit(2)
    try: main(a)
    except L.Err as e: print('STOPPED:', e); sys.exit(1)
