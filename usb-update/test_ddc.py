#!/usr/bin/env python3
"""Offline test of ddc.py's precise command: runs the machine code of a built package. Never talks to a monitor.  python3 test_ddc.py [27GP950|27GP95R]"""
import contextlib, functools, glob, io, os, sys
import ddc, lgflash as L, make_package as K
HERE = os.path.dirname(os.path.abspath(__file__)) + '/'; sx = lambda v, b: v - (1 << b) if v >> (b - 1) & 1 else v; MASK = 0xffffffff
class Cpu:
    """the few AEON R2 instructions the added code uses; functions of the original firmware are Python stand-ins"""
    def __init__(s, app, x): s.a, s.x, s.M = app, x, {}
    def w(s, a, v, n): [s.M.__setitem__(a + k, v >> 8 * k & 255) for k in range(n)]
    def r(s, a, n): return sum(s.M.get(a + k, 0) << 8 * k for k in range(n))
    def run(s, pc, args, stubs):
        R = [0] * 32; R[1], R[9] = 0x7000000, 0x1234; R[3:3 + len(args)] = args
        for _ in range(3000):
            if pc == 0x1234: return R[3]
            if pc in stubs: R[3] = stubs[pc](R) or 0; pc = R[9]; continue
            assert s.x['room'] <= pc < s.x['room'] + s.x['size'], hex(pc); o = pc - 0x203800; h = s.a[o]; n = 2 if h >> 5 == 4 else 3 if h >> 7 == 0 else 4; w = int.from_bytes(s.a[o:o + n], 'big'); nx = pc + n
            if n == 2:
                t, d, i = w >> 10, w >> 5 & 31, w & 31
                if w == 0x8529: nx = R[9]
                else: R[d] = {0x26: lambda: sx(i, 5), 0x27: lambda: R[d] + sx(i, 5), 0x22: lambda: R[i], 0x23: lambda: R[d] + R[i]}[t]() & MASK
            elif n == 3:
                t, d, a, i = w >> 18, w >> 13 & 31, w >> 8 & 31, w & 255
                if t == 8: nx = pc + sx(w >> 2 & 255, 8) if (R[d] == 0) == (w & 3 == 0) else nx
                elif t == 6: s.w(R[a] + i, R[d], 1)
                elif t == 3 and i & 3 == 0: s.w(R[a] + i, R[d], 4)
                else: R[d] = {0x13: lambda: R[a] >> (i >> 3) if i & 7 else R[a] << (i >> 3), 7: lambda: R[a] + sx(i, 8), 0x14: lambda: R[a] | i, 0x15: lambda: R[a] & i, 4: lambda: s.r(R[a] + i, 1), 3: lambda: s.r(R[a] + (i & ~3), 4),
                              0x10: lambda: {3: lambda: R[a] * R[i >> 3], 1: lambda: R[a] // R[i >> 3], 5: lambda: R[a] - R[i >> 3]}[i & 7]()}[t]() & MASK
            else:
                t, d, a, i = w >> 26, w >> 21 & 31, w >> 16 & 31, w & 0xffff; ad = R[a] + sx(i & ~1 if t in (0x3a, 0x3b) else i, 16) & MASK
                if t == 0x39: nx = pc + sx(w & 0x3fffffe, 26) // 2; R[9] = R[9] if w & 1 else pc + 4
                elif t == 0x35: nx = pc + sx(i >> 3, 13) if {2: R[d] == R[a], 6: R[d] != R[a], 5: R[d] > R[a], 1: R[d] <= R[a]}[i & 7] else nx
                elif t in (0x3e, 0x3b): s.w(ad, R[d], 1 if t == 0x3e else 2)
                else: R[d] = {0x30: lambda: (w >> 5 & 0xffff) << 16, 0x32: lambda: R[a] | i, 0x3f: lambda: ad, 0x3c: lambda: s.r(ad, 1), 0x3a: lambda: s.r(ad, 2)}[t]() & MASK
            pc = nx
        raise AssertionError('endless loop')
VER = {'27GP95R': '4.02', '27GP950': '4.07'}
@functools.cache
def firmware(model): return L.app(L.load(glob.glob(HERE + 'MODEL_%s_SV%s_*_FADE0.zip' % (model, VER[model]))[0])[1])
class Mon:
    """monitor with the patched firmware; every DDC message lets some 20 ms updates pass, every seventh message is lost"""
    drop = 0; W, MSG, OUT = 0x6000000, 0x6100000, 0x6200000
    def __init__(s, model, bright, lose=True):
        s.model = model; s.x = K.X[model]; s.lab = K.cmd_code(s.x)[1]; s.c = Cpu(firmware(model), s.x); s.b, s.n, s.lose, s.q, s.out = bright, 0, lose, 0, b''
        s.shown = s.normal(); s.seen = [s.shown]
    def normal(s):
        x = ((s.b * 255 + 51) // 100 * 1000 + 128) // 255; l = 20 + (x * 30 + 151) // 300 if x < 300 else 50 + ((x - 300) * 45 + 251) // 500 if x < 800 else 95 + ((x - 800) * 14 + 101) // 200; return l, min(255, s.b * s.b)
    def update(s):
        c, W = s.c, s.W; l, n = s.normal(); c.w(W + 0x1a0, 2, 2); c.w(W + 0x21c, n, 1); c.w(W + 0x199, s.shown[1], 1); c.w(W + 0x214, 1, 2); c.w(W + 0x216, 1, 2)
        for k in range(2): c.w(W + 0xdc + 2 * k, s.shown[0], 2); c.w(W + 0x1a2 + 2 * k, l, 2)
        c.run(s.lab['work'], [W], {s.x['work']: lambda R: 0}); tl, tn, st = c.r(W + 0x1a2, 2), c.r(W + 0x21c, 1), c.r(W + 0x216, 2); go = lambda a, b, k: b if abs(a - b) <= k else a + (k if b > a else -k)
        new = go(s.shown[0], tl, st), go(c.r(W + 0x199, 1), tn, 1); s.seen += [(new[0], s.shown[1]), new] if new[0] != s.shown[0] and new[1] != s.shown[1] else [new]; s.shown = new       # level is sent first
    def settle(s, k=400):
        same = 0
        for _ in range(k):
            old = s.shown; s.update(); same = same + 1 if s.shown == old else 0
            if same == 14: return                                           # a fade never pauses that long
    def write(s, a, d, opt=3):
        for _ in range(4): s.update()
        s.n += 1; d = bytes(d); c = s.c
        if s.lose and s.n % 7 == 0: return
        if d[2] == 3 and s.drop: s.sets += 1
        if d[2] == 3 and s.drop and s.sets <= s.drop: return               # the first messages that set something are lost
        for k, y in enumerate(d): c.w(s.MSG + k, y, 1)
        if d[2] == 3: c.run(s.lab['set'], [s.MSG], {s.x['set']: lambda R: setattr(s, 'b', d[5]) if d[3] == 0x10 else None}); return
        def get(R):
            v = {0x10: (0, s.b), 0xc9: tuple(map(int, VER[s.model].split('.'))), 0xfb: (0, 1), 0x50: (0, 2)}.get(d[3], (0, 0))
            for k, y in enumerate((0x6e, 0x88, 2, 0, d[3], 1, 0, 100, *v)): c.w(s.OUT + k, y, 1)
            return 8
        def csum(R):
            z = 0x50
            for k in range(10): z ^= c.r(s.OUT + k, 1)
            return z
        def orig(R): get(R); c.w(s.OUT + 10, csum(R), 1); return 8
        c.run(s.lab['get'], [s.MSG, s.OUT], {s.x['get']: orig, s.x['sum']: csum}); s.out = bytes(c.r(s.OUT + k, 1) for k in range(11))
    def read(s, a, n): s.update(); return s.out[:n]
light = lambda p: p[0] * p[1]
def ref(p):
    """light (level x current) for E1 = p, 100 per slider step"""
    if not p: return 1
    b = min(99, p // 100); (l0, _), (l1, _) = ddc.slider(b), ddc.slider(b + 1)
    return max(20, ((100 * l0 + (l1 - l0) * (p - 100 * b)) * min(65280, min(p, 1600) ** 2 * 256 // 10000) + 12800) // 25600)
def check(model):
    t = [0.]; ddc.time = type('T', (), dict(time=staticmethod(lambda: t[0]), sleep=staticmethod(lambda x: t.__setitem__(0, t[0] + x)))); n = 0
    for lose in (False, True):
        for bright in (0, 1, 2, 5, 10, 16, 40, 100):
            for first in (None, 0, .5, 1.2, 2.9, 5, 8.6, 100):
                s = Mon(model, bright, lose); m = L.Monitor(s, ddc.time.sleep); settle = s.settle
                if first is not None: ddc.set_light(m, first); settle()
                a = light(s.shown); s.seen = [s.shown]; ddc.set_light(m, 0); settle(); v = [light(p) for p in s.seen]
                assert s.shown == (20, 0) and max(v) <= a * 1.07 and tuple(m.vcp(ddc.PAIR)) == (20, 0), (bright, first, s.shown, a, max(v))      # dark, and never brighter on the way
                s.seen = []; ddc.set_light(m, 0); s.b = 50; settle(20); assert all(light(p) == 0 for p in s.seen); s.b = bright        # again, and menu changes: stays dark
                s.seen = [s.shown]; ddc.set_light(m, 1.9); settle(); assert abs(light(s.shown) / ref(190) - 1) < .05 and max(map(light, s.seen)) <= ref(190) * 1.07
                ddc.set_light(m, 0); settle(); assert light(s.shown) == 0; ddc.set_light(m, None); settle(); assert s.shown == s.normal() and tuple(m.vcp(ddc.PAIR)) == (0, 0); n += 1
    # "off" must work whatever message is lost, also after pair, where the light command reads "off" already
    for start in ((20, 0), (68, 255), (24, 4), None):
        for bright in (0, 9, 50):
            for gone in range(1, 5):
                s = Mon(model, bright, False); m = L.Monitor(s, ddc.time.sleep)
                if start: ddc.set_pair(m, *start); s.settle()
                s.drop, s.sets = gone, 0; ddc.set_light(m, None); s.settle(); assert s.shown == s.normal() and s.c.r(s.x['st'] + 2, 2) == 0, (start, bright, gone, s.shown)
    # numbers: two monitors of the same model and one unknown; a command changes only the chosen one
    P = '/arm-io/dcpext%d/dispext%d:dcpav-service-epic:0/DCPAVServiceProxy'; A, B, C_ = Mon(model, 30, False), Mon(model, 30, False), Mon(model, 30, False); C_.write = lambda *a: (_ for _ in ()).throw(L.Err('silent'))
    mo = lambda s: L.Monitor(s, ddc.time.sleep); a, b, c = mo(A), mo(B), mo(C_); found = [(P % (3, 3), c), (P % (1, 1), b), (P % (0, 0), a)]
    assert ddc.number(found) == ddc.number(found[::-1]) == [(1, a), (2, b), (4, c)] and ddc.number(found[:2]) == [(2, b), (4, c)] and ddc.number([('odd', a), ('odd', b)])[1][0] == 2 and ddc.number([]) == []
    ddc.monitors = lambda: ddc.number(found); out = io.StringIO()
    with contextlib.redirect_stdout(out):
        for s, o, k in ((A, B, '1'), (B, A, '2')):
            was = o.shown; ddc.main(['precise', k, '2.3']); s.settle(); assert abs(light(s.shown) / ref(230) - 1) < .03 and o.shown == was
            ddc.main(['rough', k, '40']); assert s.b == 40 and o.b == 30; ddc.main(['precise', k, 'off']); s.settle(); assert s.shown == s.normal(); ddc.main(['rough', k, '30'])
            s.settle()
        ddc.main([])
    assert out.getvalue().count(': %s, firmware' % model) == 2 and '\n4: no usable answer' in out.getvalue()
    for k in ('3', '4', '0'):
        try: ddc.main(['precise', k, '5']); raise AssertionError(k)
        except L.Err: pass
    for bad in (-1, -.01, 100.01, 545, float('nan'), float('inf')):
        try: ddc.set_light(m, bad); raise AssertionError(bad)
        except L.Err: pass
    # the firmware's own conversion: same light as the slider at every whole number, never darker for a higher value; everything else is ignored
    s = Mon(model, 50); c, st = s.c, s.x['st']; v = []
    for p in (*range(10001), 10001, 20000, 65534, 65535):
        for k, y in enumerate((0x51, 0x84, 3, 0xe1, p >> 8, p & 255)): c.w(s.MSG + k, y, 1)
        c.w(st, 7777, 2); c.run(s.lab['set'], [s.MSG], {}); v.append(c.r(st, 2)); assert p > 10000 or v[p] == ref(p), p
    assert v[10001:] == [7777, 7777, 7777, 0] and v[0] == 1 and v[1] == 20 and v[10000] == ddc.TOP and all(x <= y for x, y in zip(v, v[1:10001]))
    for b in range(1, 101): s.b = b; assert v[100 * b] == light(s.normal()), b
    assert ddc.light_kind(L.Monitor(s, ddc.time.sleep), (4, 2)) == 'new' and all(abs(ddc.value(k / 100) - v[k]) <= 1 + v[k] / 200 for k in range(100, 10001))
    print('PASS %s: %d starting points: light 0 is dark without a flash, also with lost messages; stays dark; other values and off work afterwards' % (model, n))
if __name__ == '__main__':
    for x in sys.argv[1:] or ('27GP950', '27GP95R'): check(x)
