#!/usr/bin/env python3
"""Offline test: a simulated monitor built from the dumps. Never opens the USB device."""
import sys, os, time; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); import lgflash as L
H = os.path.dirname(os.path.abspath(__file__)) + '/'
class Sim:
    def __init__(s, flash, ver, die=None, corrupt=None):
        s.f, s.ver, s.die, s.corrupt, s.n = bytearray(flash), ver, die, corrupt, 0; s.wel = s.cs = s.isp = False; s.c = b''; s.out = b''; s.regs = {}; s.touched = set(); s.ops = 0; s.order = []
    def write(s, a, d, opt=3):
        d = bytes(d); s.ops += 1
        if s.die and s.ops > s.die: raise L.Err('cable pulled')
        if a == 0x37:
            t = s.f[0x10000]; v = {0xC9: s.ver, 0xCF: tuple(s.f[(0x9a0000 if t & 16 else 0x1b0000):][:2]), 0xFB: (0, 1 if t & 1 else 2), 0x50: (0, 1 if t & 16 else 2)}[d[3]]
            r = bytes([0x6e, 0x88, 2, 0, d[3], 1, 0, 255, *v]); c = 0x50
            for x in r: c ^= x
            s.out = r + bytes([c]); return
        if a == 0x5b:
            if d[0] == 0x10 and opt == 1: s.sel = d[1:]
            elif d[0] == 0x10: s.regs[d[1:-1]] = d[-1]; s.by = d == bytes([0x10, 0, 0, 4, 0xb7, 0xe0])
            return
        if a == 0x59:
            if d[0] == 0x10 and opt == 1: s.sel = d[1:]
            elif d[0] == 0x10 and len(d) > 3: s.regs[d[1:-1]] = d[-1]
            return
        assert a == 0x49
        if d == b'MSTAR': s.isp = True; return
        assert s.isp
        if s.cs and s.more: s.c += d; s.more = opt != 0x42; return
        if d[0] == 0x10: s.c = d[1:]; s.cs = True; s.more = opt == 1
        elif d == b'\x11': s.rd = True
        elif d == b'\x12': s.end(); s.cs = False
        elif d == b'\x24': s.isp = False
    more = False; by = False
    def end(s):
        c = s.c; s.c = b''
        if not c: return
        ad = int.from_bytes(c[1:4], 'big') if len(c) > 3 else 0
        if c[0] == 6: s.wel = True
        elif c[0] == 4: s.wel = False
        elif c[0] in (0xd8, 0x20, 2):
            assert s.wel, 'no write enable'; s.wel = False; z = {0xd8: 0x10000, 0x20: 0x1000}.get(c[0])
            if z: assert ad % z == 0; s.f[ad:ad + z] = b'\xff' * z; s.touched.add((ad, z)); s.order.append(ad)
            else:
                p = c[4:]; assert (ad & 255) + len(p) <= 256; s.order.append(ad)
                for i, x in enumerate(p): s.f[ad + i] &= x
                if s.corrupt == ad: s.f[ad] ^= 1
        elif c[0] == 1: assert s.wel; s.wel = False
    def read(s, a, n):
        if a == 0x37: return s.out[:n]
        if a == 0x5b and s.regs.get(bytes([0, 0, 4, 0xba])) == 0x0f: raise L.Err('I2C read error 4 from 5b')
        if a in (0x59, 0x5b): return bytes([s.regs.get(s.sel, 0x40)])
        if not s.by: raise L.Err('I2C read error 4 from 49')
        c = s.c
        if c[0] == 5: return b'\0'
        if c[0] == 0x9f: return bytes.fromhex('ef4018')
        if c[0] == 3: ad = int.from_bytes(c[1:4], 'big'); return bytes(s.f[ad:ad + n])
        raise AssertionError(c)
def run(dump, ver, pkg, **k):
    F = open(H + '../fw/' + dump, 'rb').read(); s = Sim(F, ver, **k); m = L.Monitor(s, lambda t: None); model, img, res = L.load(H + pkg); tag = L.gate(m.info(), model, res); err = None
    try: m.enter(); L.flash(m, img, tag, lambda x: None)
    except L.Err as e: err = str(e)
    return F, s, img, tag, err
P95, P950 = 'MODEL_27GP95R_SV4.14_DV39_MIN20_FADE0.zip', 'MODEL_27GP950_SV4.11_DV51_NV6.07_MIN20_FADE0.zip'; A = 0x800000; B = 0x9a0000
def good(dump, ver, pkg, want):
    F, s, img, tag, err = run(dump, ver, pkg); assert err is None, err; assert tag == want == s.f[0x10000]
    assert s.f[A:B] == img[0x10000:0x1b0000] and s.f[:0x10000] == F[:0x10000] and s.f[0x11000:A] == F[0x11000:A] and s.f[B:] == F[B:]
    assert s.order[-2:] == [0x10000, 0x10000] and s.order.count(0x10000) == 2; print('PASS', dump, 'full update, boot byte %02x -> %02x, nothing else changed' % (F[0x10000], tag)); return s
if __name__ == '__main__':
    w = sys.argv[1:] or ['95', '950', 'fail', 'gate', 'switch', 'flat', 'rewrite', 'rewrite-fail']
    if '95' in w: good('27gp95r 1.bin', (4, 2), P95, 0x01)
    if '950' in w: good('27gp950 1.bin', (4, 7), P950, 0x11)
    if 'fail' in w:
        x = L.Monitor.bypass; L.Monitor.bypass = lambda s: None; e = run('27gp95r 1.bin', (4, 2), P95)[4]; L.Monitor.bypass = x; assert 'error 4 from 49' in e
        for d in (5, 40, 3000, 60000):
            F, s, i, t, e = run('27gp95r 1.bin', (4, 2), P95, die=d); assert e and s.f[:A] == F[:A], d
        F, s, i, t, e = run('27gp95r 1.bin', (4, 2), P95, corrupt=0x800100); assert 'cannot be verified' in e and s.f[:A] == F[:A]; print('PASS missing bypass, interrupted or bad writes leave bank A and the boot byte untouched')
    if 'flat' in w:      # packages with a misplaced size must be refused; DONOTUSE_... stopped the 27GP95R from starting
        for f in ('DONOTUSE_MODEL_27GP95R_SV4.12_DV39_MIN20_DIM0.zip', 'MODEL_27GP95R_SV4.15_DV39_FLATTEST.zip'):
            try: L.load(H + 'obsolete/' + f); assert 0, f
            except L.Err as e: assert 'could not unpack' in str(e), e
        print('PASS images the boot loader cannot unpack are refused')
    if 'switch' in w:
        F = bytearray(open(H + '../fw/27gp95r 1.bin', 'rb').read()); F[0x10000:0x11000] = b'\1' + b'\xff' * 4095
        s = Sim(F, (4, 2)); m = L.Monitor(s, lambda t: None); m.enter(); L.switch_old(m, lambda x: None); assert s.f[0x10000] == 0 and s.f[:0x10000] == F[:0x10000] and s.f[0x10001:] == F[0x10001:]
        F[0x90000] ^= 1; s = Sim(F, (4, 2)); m = L.Monitor(s, lambda t: None); m.enter()
        try: L.switch_old(m, lambda x: None); assert 0
        except L.Err as e: assert 'checksum' in str(e) and s.f == F
        print('PASS switch back changes only the boot byte, and refuses a damaged bank A')
    def rw(die=None, bad=None):
        F = bytearray(open(H + '../fw/27gp95r 1.bin', 'rb').read()); old = L.load(H + 'obsolete/MODEL_27GP95R_SV4.13_DV39_MIN5.zip')[1]
        F[A:B] = old[0x10000:0x1b0000]; F[0x10000:0x11000] = b'\1' + b'\xff' * 4095
        if bad: F[bad] ^= 1
        F = bytes(F); s = Sim(F, (4, 13), die=die); m = L.Monitor(s, lambda t: None); model, img, res = L.load(H + P95); tag = L.gate(m.info(), model, res, 1); e = None
        try: m.enter(); L.rewrite(m, img, tag, lambda x: None)
        except L.Err as x: e = str(x)
        return F, s, img, e
    if 'rewrite' in w:
        F, s, img, e = rw(); assert e is None, e; assert s.f[0x10000] == 1 and s.f[A:B] == img[0x10000:0x1b0000] and s.f[:0x10000] == F[:0x10000] and s.f[0x10001:A] == F[0x10001:A] and s.f[B:] == F[B:]
        assert s.order[:2] == [0x10000] * 2 and s.order[-2:] == [0x10000] * 2 and s.order.count(0x10000) == 4; print('PASS rewrite: boot byte to bank A first, bank B written, boot byte back last, nothing else changed; %d operations' % s.ops)
    if 'rewrite-fail' in w:
        F, s, i, e = rw(bad=0x90000); assert 'checksum' in e and s.f == F; seen = set()
        for d in (2000, 60000, 100000, 130000, 160000, 200000):
            F, s, i, e = rw(die=d); assert e and s.f[:0x10000] == F[:0x10000] and s.f[0x10001:A] == F[0x10001:A] and s.f[B:] == F[B:], d
            t = s.f[A:B] != F[A:B]; assert s.f[0x10000] in (0, 1) and not (t and s.f[0x10000]), d; seen.add(t)
        assert seen == {False, True}, seen; print('PASS rewrite: a damaged bank A stops it, and whenever it is cut off bank B is untouched or bank A is selected')
    if 'gate' in w:
        for dump, ver, pkg in (('27gp95r 1.bin', (4, 2), P950), ('27gp950 1.bin', (4, 7), P95)):
            try: run(dump, ver, pkg); assert 0
            except L.Err as e: assert 'package is for' in str(e)
        F = bytearray(open(H + '../fw/27gp95r 1.bin', 'rb').read()); F[0x10000] = 1; m = L.Monitor(Sim(F, (4, 2)), lambda t: None)
        try: L.gate(m.info(), '27GP95R', '1.00'); assert 0
        except L.Err as e: assert 'not the spare' in str(e)
        print('PASS wrong model and wrong bank are refused')
