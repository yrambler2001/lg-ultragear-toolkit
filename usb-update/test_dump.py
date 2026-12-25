#!/usr/bin/env python3
"""Offline test of dump_usb.py on a simulated monitor with faults. Never opens USB.  python3 test_dump.py [27GP950|27GP95R] [case ...]"""
import json, os, random, sys, tempfile
import dump_usb as D, lgflash as L, test_lgflash as T
Q = lambda *a: None
MODEL = '27GP950'
if sys.argv[1:2] and sys.argv[1] in ('27GP950', '27GP95R'): MODEL = sys.argv.pop(1)
VER, OTHER, NEWVER = ((4, 7), ('27gp95r', (4, 2)), (4, 8)) if MODEL == '27GP950' else ((4, 2), ('27gp950', (4, 7)), (4, 15))
F = open(T.H + '../fw/%s 1.bin' % MODEL.lower(), 'rb').read()
class Bus(T.Sim):
    """fault(sim, address, data) may change the data, raise, or switch flash mode off"""
    fault = None; lost = False
    def write(s, a, d, opt=3):
        if a == 0x49 and bytes(d) == b'MSTAR': s.lost = False
        super().write(a, d, opt)
    def read(s, a, n):
        c = s.c; d = super().read(a, n)
        if a == 0x49:
            if s.lost: return b'\xff' * n if c[0] != 5 else b'\0'
            if c[0] == 3 and s.fault: d = s.fault(s, int.from_bytes(c[1:4], 'big'), d)
        return d
def mon(flash=F, fault=None, ver=VER): s = Bus(flash, ver); s.fault = fault; return s, L.Monitor(s, lambda t: None)
def go(out, flash=F, fault=None, ver=VER, log=Q):
    s, m = mon(flash, fault, ver); before = bytes(s.f)
    try: return D.dump(m, m.info(), out, log), s
    finally: assert bytes(s.f) == before and not s.touched and not s.isp, 'the flash was changed or flash mode is still on'
def fails(what, f, *a, **k):
    try: f(*a, **k)
    except what as e: return str(e)
    raise AssertionError('no error')
def once(at, act):
    left = [1]
    def f(s, a, d):
        if left[0] and a <= at < a + len(d): left[0] = 0; return act(s, a, d)
        return d
    return f
def err(s, a, d): raise L.Err('I2C read error 4 from 49')
def ctrlc(s, a, d): raise KeyboardInterrupt
def flip(s, a, d): return bytes([d[0] ^ 4]) + d[1:]
def drop(s, a, d): s.lost = True; return b'\xff' * len(d)
def size(p): return os.path.getsize(p)
def only(t): return sorted(os.listdir(t))
NEW = bytearray(F); NEW[0xf12345:0xf12355] = os.urandom(16); NEW = bytes(NEW)
def case_full(t):
    l = []; d, s = go(t + '/a.bin', NEW, log=l.append); assert d == NEW == open(t + '/a.bin', 'rb').read() and only(t) == ['a.bin'] and any('f10000-f1ffff' in x for x in l) and os.stat(t + '/a.bin').st_mode & 0o77 == 0
    return 'full read is exact, only the changed area is reported, file is private, flash untouched'
def case_glitch(t):
    n = [0]; R = random.Random(1); bad = {R.randrange(0, D.SIZE) for _ in range(12)} | {0, D.SIZE - 1, 0xf12345}
    acts = [once(a, R.choice((flip, err, drop))) for a in bad] + [once(0xf12345, flip)]
    def f(s, a, d):
        for g in acts: d = g(s, a, d)
        return d
    assert go(t + '/a.bin', NEW, f)[0] == NEW; return 'wrong bits, I2C errors and lost flash mode at 16 places: result still exact'
def case_resume(t):
    o = t + '/a.bin'; fails(KeyboardInterrupt, go, o, fault=once(0x345678, ctrlc)); assert size(o + '.part') == 0x340000
    with open(o + '.part', 'ab') as f: f.write(b'x' * 1234)                    # torn block, as after a crash
    fails(KeyboardInterrupt, go, o, fault=once(0x340010, ctrlc)); assert size(o + '.part') == 0x340000
    l = []; assert go(o, log=l.append)[0] == F and 'continuing at 340000' in l and only(t) == ['a.bin']
    return 'Ctrl-C twice and a torn block: continues and the result is exact'
def case_reenter(t):
    n = [0]
    def f(s, a, d):
        if a % 0x100000 == 0x8000 - 0x8000 % 56 or a == 0x230000: n[0] += 1; return drop(s, a, d) if n[0] % 3 else d
        return d
    l = []; assert go(t + '/a.bin', fault=f, log=l.append)[0] == F and sum('left flash mode' in x for x in l) > 3; return 'flash mode lost again and again: switched on again, nonsense data never saved (%d times)' % sum('left flash mode' in x for x in l)
def case_dead(t):
    o = t + '/a.bin'; dead = [0]
    def pulled(s, a, d):
        if a >= 0x200000 or dead[0]: dead[0] = 1; raise L.Err('USB send failed')
        return d
    m = fails(L.Err, go, o, fault=pulled); assert 'cannot be read reliably' in m and size(o + '.part') == 0x200000
    # nothing answers any more, not even when leaving flash mode
    s, mo = mon(); real = s.write; i = mo.info()
    def w(a, d, opt=3):
        if s.c[:1] == b'\3' and int.from_bytes(s.c[1:4], 'big') >= 0x210000: s.gone = True
        if getattr(s, 'gone', 0): raise L.Err('USB send failed')
        real(a, d, opt)
    s.write = w; l = []; fails(L.Err, D.dump, mo, i, o, l.append); assert size(o + '.part') == 0x210000 and any('could not leave' in x for x in l) and D.NOTE in l
    assert go(o)[0] == F; return 'cable pulled: stops, keeps what it has, says what to do, and continues later'
def case_unstable(t):
    R = random.Random(2)
    def f(s, a, d): return bytes([R.randrange(256)]) + d[1:] if 0xf20000 <= a < 0xf20038 else d
    o = t + '/a.bin'; m = fails(L.Err, go, o, fault=f); assert 'f20000 cannot be read reliably' in m and size(o + '.part') == 0xf20000 and not os.path.exists(o); return 'a place that always reads differently is never saved as good'
def case_refuse(t):
    o = t + '/a.bin'; fails(KeyboardInterrupt, go, o, fault=once(0x25000, ctrlc)); FO = open(T.H + '../fw/%s 1.bin' % OTHER[0], 'rb').read()
    assert 'unfinished file is from ' + MODEL in fails(L.Err, go, o, FO, ver=OTHER[1]); assert 'unfinished file is from' in fails(L.Err, go, o, ver=NEWVER); assert size(o + '.part') == 0x20000
    x = bytearray(open(o + '.part', 'rb').read()); x[-5] ^= 1; open(o + '.part', 'wb').write(x); assert 'differs from the monitor' in fails(L.Err, go, o)
    os.remove(o + '.part.json'); assert 'no valid' in fails(L.Err, go, o); open(o + '.part.json', 'w').write('{'); assert 'no valid' in fails(L.Err, go, o)
    import fcntl; json.dump(dict(model=MODEL, version=list(VER), spare_bank=2), open(o + '.part.json', 'w')); h = open(o + '.part', 'r+b'); fcntl.flock(h, fcntl.LOCK_EX); assert 'another run' in fails(L.Err, go, o); h.close()
    open(o, 'w').write('mine'); assert 'exists already' in fails(L.Err, go, o) and open(o).read() == 'mine'; return 'other monitor, other firmware, damaged or missing files, second run, existing output: all refused, nothing overwritten'
def case_disk(t):
    o = t + '/a.bin'; u = D.shutil.disk_usage; D.shutil.disk_usage = lambda p: type('X', (), dict(free=1 << 20)); assert 'free disk space' in fails(L.Err, go, o); D.shutil.disk_usage = u
    real = os.fsync; n = [0]
    def full(fd):
        n[0] += 1
        if n[0] == 5: raise OSError(28, 'No space left on device')
        real(fd)
    os.fsync = full
    try: fails(OSError, go, o)
    finally: os.fsync = real
    assert go(o)[0] == F; return 'disk full before or during the run: stops cleanly and continues later'
def case_noref(t):
    r = D.reference; D.reference = lambda m: None
    try: assert go(t + '/a.bin', NEW, once(0x123456, flip))[0] == NEW
    finally: D.reference = r
    return 'without an old dump everything is read twice, a wrong bit is still caught'
def case_check(t):
    for n in ('27gp950 1', '27gp95r 1'): assert D.report(open(T.H + '../fw/%s.bin' % n, 'rb').read(), Q)
    x = bytearray(open(T.H + '../fw/27gp95r 1.bin', 'rb').read()); x[0x10000] = 1; assert not D.report(bytes(x), Q)        # empty bank selected
    x = bytearray(F); x[0x70000] ^= 1; assert not D.report(bytes(x), Q) and not D.report(F[:-1], Q) and not D.report(b'', Q)
    img = L.load(T.H + (T.P950 if MODEL == '27GP950' else T.P95))[1]; y = bytearray(F); y[0x800000:0x9a0000] = img[0x10000:0x1b0000]; y[0x10000] |= 1; y = bytes(y); assert D.report(y, Q); l = []; assert go(t + '/p.bin', y, ver=NEWVER, log=l.append)[0] == y and any('bank B is selected' in x for x in l)
    bad = bytearray(F); bad[0x60000] ^= 1; l = []; assert go(t + '/b.bin', bytes(bad), log=l.append)[0] is None and 'FAILED' in l[-1] and open(t + '/b.bin', 'rb').read() == bad
    return 'both real dumps pass; damaged or short ones do not; a patched monitor is read and recognised'
def case_pick(t):
    a, b = 0x9a39, 0x9a8a; assert L.pick([a]) == L.pick([b]) == 0 and L.pick([a, b], '27GP950') == 1 and L.pick([a, b], '27GP95R') == 0 and L.pick([b, a], '27GP95R') == 1
    assert 'say which model' in fails(L.Err, L.pick, [a, b]) and 'unplug one' in fails(L.Err, L.pick, [a, a], '27GP95R') and 'connected: 27GP95R' in fails(L.Err, L.pick, [a], '27GP950') and 'none' in fails(L.Err, L.pick, [])
    import patch; seen = []; h, c, w = L.Hid, patch.apps_closed, D.dump; s, m = mon(); patch.apps_closed = Q; L.Hid = lambda want=None: seen.append(want) or s; D.dump = lambda m, i, o, log: seen.append((i['model'], os.path.basename(o))) or b'x'
    try:
        o = t + '/a.bin'; assert D.main([o, '--yes']) == 0 and D.main([MODEL.lower(), o, '--yes']) == 0 and seen == [None, (MODEL, 'a.bin'), MODEL, (MODEL, 'a.bin')]
        assert 'says it is' in fails(L.Err, D.main, [OTHER[0], o, '--yes']); assert D.main([MODEL]) == D.main(['check']) == D.main([]) == D.main(['27GP999', o]) == 2
    finally: L.Hid, patch.apps_closed, D.dump = h, c, w
    return 'one or both monitors connected, right and wrong model named'
if __name__ == '__main__':
    for n in sys.argv[1:] or [k[5:] for k in globals() if k.startswith('case_')]:
        with tempfile.TemporaryDirectory() as t: print('PASS', MODEL, n + ':', globals()['case_' + n](t), flush=True)
