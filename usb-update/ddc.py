#!/usr/bin/env python3
"""Talk to the LG monitors with normal DDC/CI over the video cable (Apple Silicon Mac). No USB cable needed.

  python3 ddc.py                       show model, firmware version, banks and brightness of every monitor
  python3 ddc.py rough 27GP95R 10      the monitor's own brightness, like the slider in its menu: whole numbers 0 to 100, no decimals
  python3 ddc.py precise 27GP95R 2.1   the same scale with decimals and a smooth fade: 0 (no light) to 100. "off" = back to the monitor's own brightness
  python3 ddc.py pair 27GP95R 20 7     the two raw numbers: backlight level (20-255) and LED current (0-255, 0 = dark).
                                       At once, can flash for 20 ms
precise and pair need the patched firmware (patch.py). While active, rough and the monitor's menu have no effect.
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
OLD = {(4, 14), (4, 11), (4, 15), (4, 8)}; NO_DARK = {(4, 15), (4, 8)}; OFF = 65535       # OLD: our earlier versions, where E1 = level x current
def send(m, code, v, wait=.2):
    q = bytes([0x51, 0x84, 3, code, v >> 8, v & 255]); c = 0x6e
    for x in q: c ^= x
    m.b.write(0x37, q + bytes([c])); time.sleep(wait)
def set_brightness(m, v):
    if not 0 <= v <= 100: raise L.Err('rough is 0 to 100')
    send(m, 0x10, v)
def put(m, code, v):
    """send, read back, repeat if the message got lost"""
    for t in range(4):
        send(m, code, v, .05); r = quick(m, code)
        if r[0] << 8 | r[1] == v: return
    raise L.Err('the monitor reports %d instead of %d' % (r[0] << 8 | r[1], v))
def release(m, code):
    """back to the monitor's own brightness. The answer to LIGHT can already be "off" before (after pair, or after dark on the earlier versions),
    so a lost message shows only in the light itself: it must start to change"""
    was = tuple(quick(m, PAIR))
    for t in range(6):
        send(m, LIGHT, code, .05)
        if was == (0, 0): put(m, LIGHT, code); return
        for k in range(3):
            if tuple(quick(m, PAIR)) != was: return
    raise L.Err('the monitor does not go back to its own brightness; cutting its power does')
def set_pair(m, l, n):
    """level and LED current at once, without a fade; (0, 0) = normal brightness"""
    if (l, n) != (0, 0) and not (20 <= l <= 255 and 0 <= n <= 255 and l * n <= TOP): raise L.Err('level 20-255, current 0-255, level x current at most %d' % TOP)
    put(m, PAIR, l << 8 | n)
# --- only for the earlier versions of the firmware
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
def slider(b):
    """light (level x current) of the patched firmware at slider position b, a whole number"""
    x = ((b * 255 + 51) // 100 * 1000 + 128) // 255
    l = 20 + (x * 30 + 151) // 300 if x < 300 else 50 + ((x - 300) * 45 + 251) // 500 if x < 800 else 95 + ((x - 800) * 14 + 101) // 200
    return l, min(255, b * b)
def value(p):
    """slider position with decimals -> value for the light command: exactly the slider's light at whole numbers, in between level and current in between"""
    if p == 0: return 1                                                      # dark
    if not 0 < p <= 100: raise L.Err('precise is 0 to 100, decimals allowed')
    b = min(99, int(p)); (l0, _), (l1, _) = slider(b), slider(b + 1)
    return min(TOP, max(20, round((l0 + (l1 - l0) * (p - b)) * min(255, p * p))))
def position(v):
    """the other way round, for showing"""
    if v < 20: return 0
    lo, hi = 0.5, 100
    for _ in range(40): mid = (lo + hi) / 2; lo, hi = (mid, hi) if value(mid) < v else (lo, mid)
    return hi
def set_light_old(m, p):
    if p is None: return release(m, 0)
    v = value(p)
    if v == 1: return set_dark(m)
    put(m, LIGHT, v); return v
# ---
def light_kind(m, version):
    """how to talk to the light command: "new", "old" or None. The new firmware answers with the maximum 10000"""
    quick(m, LIGHT); return 'new' if m.top == 10000 else 'old' if tuple(version) in OLD else None
def set_light(m, p):
    """the monitor fades to slider position p (0 to 100, decimals allowed) by itself; None = back to its own brightness"""
    if p is not None and not 0 <= p <= 100: raise L.Err('precise is 0 to 100, decimals allowed')
    if p is None: release(m, OFF)
    else: put(m, LIGHT, round(p * 100))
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
            k = light_kind(m, i['version'])
            if k:
                p, t = m.vcp(PAIR), m.vcp(LIGHT); t = t[0] << 8 | t[1]; t = position(t) if k == 'old' and t else None if t in (0, OFF) and k == 'old' or t == OFF else t / 100
                print('  precise control: ' + ('level %d, LED current %d' % p + ('' if t is None else ', precise %.2f' % t) if p[0] else 'off'))
        elif i['model'] != a[1]: continue
        elif a[0] == 'rough': set_brightness(m, int(a[2])); print(a[1], 'brightness', m.vcp(0x10)[1])
        else:
            k = light_kind(m, i['version'])
            if not k: raise L.Err('the %s does not run the firmware with the precise light command (patch.py)' % a[1])
            light = set_light if k == 'new' else set_light_old
            if a[0] == 'pair': set_pair(m, int(a[2]), int(a[3])); print(a[1], 'level %s, current %s' % (a[2], a[3]))
            elif a[2] == 'off': light(m, None); print(a[1], 'back to its own brightness')
            else: light(m, float(a[2])); print(a[1], 'precise %s' % a[2] if float(a[2]) else 'no light. Light again: ddc.py precise %s off' % a[1])
        n += 1
    if not n: raise L.Err('no matching monitor')
if __name__ == '__main__':
    a = sys.argv[1:]
    try:
        if a and not (a[0] in ('rough', 'precise', 'pair') and len(a) == (4 if a[0] == 'pair' else 3)): raise ValueError
        if a and a[2] != 'off': [float(x) if a[0] == 'precise' else int(x) for x in a[2:]]
        if a and a[0] == 'rough': int(a[2])
    except ValueError:
        if a[0] == 'rough' and len(a) == 3: print('STOPPED: rough takes only whole numbers. With decimals: ddc.py precise %s %s' % (a[1], a[2]) if a[2] != 'off' else 'STOPPED: "off" belongs to precise')
        else: print(__doc__)
        sys.exit(2)
    try: main(a)
    except L.Err as e: print('STOPPED:', e); sys.exit(1)
