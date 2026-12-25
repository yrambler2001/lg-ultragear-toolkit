#!/usr/bin/env python3
"""Offline test: the package made from a dump holds the same firmware as the one made from LG's original package. Needs both."""
import os, shutil, subprocess, sys, tempfile
import lgflash as L, make_package as K
H = K.HERE + '/'
for model in sys.argv[1:] or K.ORIGINAL:
    d = open(K.dump_file(model), 'rb').read(); stock, zip_ = K.original(model); assert zip_ and K.from_dump(d, model) == stock
    for bad in (d[:-1], d[:0x90000] + bytes([d[0x90000] ^ 1]) + d[0x90001:], open(K.dump_file('27GP950' if model == '27GP95R' else '27GP95R'), 'rb').read()):
        try: K.from_dump(bad, model); raise AssertionError('accepted')
        except L.Err: pass
    with tempfile.TemporaryDirectory() as t:                              # a fresh copy of the repository, as somebody else would have it
        root = H + '../'; files = subprocess.run(['git', 'ls-files'], cwd=root, capture_output=True, text=True, check=True).stdout.split()
        for f in files: os.makedirs(os.path.dirname(t + '/' + f) or t, exist_ok=True); shutil.copy(root + f, t + '/' + f)
        run = lambda: subprocess.run([sys.executable, 'patch.py', 'build', model], cwd=t + '/usb-update', capture_output=True, text=True)
        r = run(); assert r.returncode and 'First dump it' in r.stdout, r.stdout + r.stderr
        os.mkdir(t + '/fw'); p = t + '/fw/%s.bin' % model.lower(); patched = bytearray(d); patched[0x800000:0x9a0000] = bytes(0x1a0000); patched[0x10000] |= 1
        open(p, 'wb').write(d[:0x20000] + b'x' + d[0x20001:]); r = run(); assert r.returncode and 'must be updated' in r.stdout, r.stdout + r.stderr
        open(p, 'wb').write(patched); r = run(); assert not r.returncode, r.stdout + r.stderr
        import patch; new = L.load(r.stdout.split('\n')[-2]); old = patch.package(model); assert new[1] == old[1] and new[2] == old[2]
    print('PASS %s: a fresh copy asks for a dump, refuses another firmware version, and makes the same patched firmware from a dump' % model)
