#!/usr/bin/env python3
"""Offline test of patch.py on a simulated monitor. Never opens USB."""
import sys, patch as P, lgflash as L, test_lgflash as T
q = lambda *a: None
def mon(dump, ver): F = open(T.H + '../fw/' + dump, 'rb').read(); s = T.Sim(F, ver); return F, s, L.Monitor(s, lambda t: None)
w = sys.argv[1:] or ['95', '950']
for k, dump, v0, model, b0, b1 in (('95', '27gp95r 1.bin', (4, 2), '27GP95R', 0, 1), ('950', '27gp950 1.bin', (4, 7), '27GP950', 0x10, 0x11)):
    if k not in w: continue
    F, s, m = mon(dump, v0); say = lambda t: model.lower()
    try: P.patch(m, m.info(), 0, lambda t: 'no', q); assert 0
    except L.Err: assert s.f == F
    P.restore(m, m.info(), say, q); assert s.f == F
    P.patch(m, m.info(), 0, say, q); img = P.package(model, 0)[1]; same = lambda: s.f[:0x10000] == F[:0x10000] and s.f[0x11000:T.A] == F[0x11000:T.A] and s.f[T.B:] == F[T.B:]
    assert s.f[T.A:T.B] == img[0x10000:0x1b0000] and s.f[0x10000] == b1 and same()
    def cycle(ver): global s, m; s = T.Sim(s.f, ver); m = L.Monitor(s, lambda t: None)      # power cable off and on
    cycle(tuple(map(int, P.version(model, 0).split('.'))))
    P.patch(m, m.info(), 24, say, q); assert s.f[T.A:T.B] == P.package(model, 24)[1][0x10000:0x1b0000] and s.f[0x10000] == b1 and same()
    cycle(tuple(map(int, P.version(model, 24).split('.')))); P.patch(m, m.info(), 0, say, q, mode='FADE'); assert s.f[T.A:T.B] == P.package(model, 0, 'FADE')[1][0x10000:0x1b0000] and s.f[0x10000] == b1 and same()
    cycle(tuple(map(int, P.version(model, 0, 'FADE').split('.')))); P.restore(m, m.info(), say, q); assert s.f[0x10000] == b0 and same(); print('PASS', model, 'refused without the model name, patched, patched again with other settings, restored; bank A never changed')
