#!/usr/bin/env python3
"""Read the whole 16 MB main flash of a 27GP950 / 27GP95R over its USB cable. Changes nothing in the flash.

  python3 dump_usb.py OUT.bin            read the connected monitor, or continue an interrupted run with the same OUT.bin
  python3 dump_usb.py 27GP950 OUT.bin    the same, but only that model (27GP950 or 27GP95R); needed when both are on USB
  python3 dump_usb.py check FILE.bin     check a finished dump (no monitor needed)

Takes about 2.5 hours for the 27GP950 and 50 minutes for the 27GP95R (blocks that changed since the old dump are read twice).
The first dump takes twice as long, because every block is read twice. BetterDisplay closed, hands off.
Every 64 KB is saved at once to OUT.bin.part. Ctrl-C is safe at any time. Before continuing, unplug the monitor's power for 10 seconds.
A block that equals the old dump in ../fw counts as confirmed; any other block is read again until two reads agree.
Afterwards the monitor needs its POWER CABLE unplugged for 10 seconds. The dump holds your serial number and probably keys: keep it private.
--yes: do not ask before starting.
"""
import fcntl, hashlib, json, os, shutil, signal, struct, subprocess, sys, time
import lgflash as L
HERE = os.path.dirname(os.path.abspath(__file__)) + '/'; SIZE, B = 0x1000000, 0x10000; NOTE = 'Unplug the POWER CABLE of the monitor for 10 seconds now.'
def reference(model):
    import make_package; p = make_package.dump_file(model); d = open(p, 'rb').read() if p else b''
    return d if len(d) == SIZE else None
def alive(m):
    """still in flash mode? Otherwise reads could return nonsense without any error"""
    return m.cmd([0x9f], 3) == m.jedec
def again(m):
    """flash mode on again; the video chip does not answer any more when it is still bypassed, then only the rest is needed"""
    try: m.enter()
    except L.Err:
        m.bypass = lambda: None
        try: m.enter()
        finally: del m.bypass
def block(m, a, ref, log):
    """one block that is confirmed by the old dump or by a second equal read"""
    last, fails = None, 0
    while fails < 6:
        try:
            if fails and fails % 2 == 0: again(m)                       # second attempt in a row failed: switch flash mode on again
            d = m.read_range(a, B)
            if not alive(m): raise L.Err('the monitor left flash mode')
        except L.Err as e: fails += 1; log('%06x: %s, trying again (%d)' % (a, e, fails)); m.sleep(.5 * fails); continue
        if d == last or ref and d == ref[a:a + B]: return d
        if last is not None: fails += 1; log('%06x: two reads differ, trying again (%d)' % (a, fails))
        last = d
    raise L.Err('%06x cannot be read reliably' % a)
def report(d, log=print):
    """checks that need no monitor; returns True if both programs are intact"""
    ok = len(d) == SIZE; log('size %d %s, SHA-256 %s' % (len(d), 'OK' if ok else 'WRONG', hashlib.sha256(d).hexdigest()))
    if not ok: return False
    for n, o in (('A', 0), ('B', 0x7f0000)):
        if n == 'B' and d[o + 0x11000:o + 0x11024] == b'\xff' * 36 and not d[0x10000] & 1: log('program in bank B: empty, and not selected'); continue
        h = struct.unpack_from('<9I', d, o + 0x11000); good = 0x11000 < h[0] < h[3] < 0x1b0000 and L.crc(d[o + h[0]:o + h[3]]) == h[5]
        log('program in bank %s: checksum %s' % (n, 'OK' if good else 'WRONG')); ok &= good
    log('boot byte %02x: bank %s is selected' % (d[0x10000], 'B' if d[0x10000] & 1 else 'A')); return ok
def changes(d, ref, log=print):
    k = [a for a in range(0, SIZE, B) if d[a:a + B] != ref[a:a + B]]; r = []
    for a in k:
        if r and r[-1][1] == a: r[-1][1] = a + B
        else: r.append([a, a + B])
    log('different from the old dump: ' + (', '.join('%06x-%06x' % (a, b - 1) for a, b in r) or 'nothing'))
def dump(m, i, out, log=print):
    """returns the finished data. Anything that stops it leaves OUT.part for the next run"""
    part, meta = out + '.part', out + '.part.json'; me = dict(model=i['model'], version=list(i['version']), spare_bank=i['spare_bank'])
    if os.path.exists(out): raise L.Err('%s exists already, nothing done' % out)
    f = os.fdopen(os.open(part, os.O_RDWR | os.O_CREAT, 0o600), 'r+b')
    try:
        try: fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError: raise L.Err('another run is writing this file')
        done = os.fstat(f.fileno()).st_size
        if done:
            try: was = json.load(open(meta))
            except (OSError, ValueError): raise L.Err('%s has no valid %s: delete or rename it to start again' % (part, os.path.basename(meta)))
            if was != me: raise L.Err('the unfinished file is from %s %s, this is %s %s' % (was.get('model'), was.get('version'), me['model'], me['version']))
        else:
            with open(meta, 'w') as j: json.dump(me, j)
        done = min(done, SIZE) // B * B; f.truncate(done)                # an incomplete block is read again
        if shutil.disk_usage(os.path.dirname(os.path.abspath(out))).free < SIZE - done + (1 << 20): raise L.Err('not enough free disk space')
        ref = reference(me['model']); log('old dump for comparison: ' + ('found' if ref else 'none, so every block is read twice (double the time)'))
        try:
            m.enter()
            if done:
                a = done - B; f.seek(a); keep = f.read(B)
                if a < 0xf00000 and block(m, a, ref, log) != keep: raise L.Err('the last saved block differs from the monitor: other monitor or damaged file')
                log('continuing at %06x' % done)
            t0, n0 = time.time(), done
            while done < SIZE:
                d = block(m, done, ref, log); f.seek(done); f.write(d); f.flush(); os.fsync(f.fileno()); done += B; s = time.time() - t0
                log('%5.1f%%  %06x saved  %.1f KB/s, about %d min left' % (100 * done / SIZE, done, (done - n0) / 1024 / max(s, .001), s / (done - n0) * (SIZE - done) / 60 + .5))
        finally:
            try: m.leave()
            except Exception as e: log('could not leave flash mode: %s' % e)
            log(NOTE)
        f.seek(0); d = f.read(); good = report(d, log)
        if ref: changes(d, ref, log)
        if os.path.exists(out): raise L.Err('%s appeared meanwhile; the data is in %s' % (out, part))
        os.rename(part, out); os.remove(meta); log('finished: %s%s' % (out, '' if good else '  BUT A CHECK FAILED, see above')); return d if good else None
    finally: f.close()
def main(a):
    yes = '--yes' in a; a = [x for x in a if x != '--yes']
    if len(a) == 2 and a[0] == 'check':
        d = open(a[1], 'rb').read(); return 0 if report(d) else 1
    want = a.pop(0).upper() if len(a) == 2 and a[0].upper() in L.PIDS.values() else None
    if len(a) != 1 or a[0].startswith('-') or a[0] == 'check' or a[0].upper() in L.PIDS.values(): print(__doc__); return 2
    if os.path.exists(a[0]): raise L.Err('%s exists already, nothing done' % a[0])
    if os.path.dirname(os.path.abspath(a[0])) == os.path.abspath(HERE + '../fw'): os.makedirs(HERE + '../fw', exist_ok=True)
    if not os.path.isdir(os.path.dirname(os.path.abspath(a[0]))): raise L.Err('the folder for %s does not exist' % a[0])
    import patch; patch.apps_closed(); m = L.Monitor(L.Hid(want))
    try: i = m.info()
    except L.Err as e: raise L.Err('%s\nIf it was in flash mode before: unplug its power cable for 10 seconds and try again.' % e)
    L.show(i)
    if not i['model']: raise L.Err('this monitor or firmware is not known')
    if want and i['model'] != want: raise L.Err('the monitor says it is a %s, not a %s' % (i['model'], want))
    print('Reads 16 MB, about %s. Read-only, but the monitor is in flash mode until its power cable is unplugged.' % {('27GP950', 1): '2.5 hours', ('27GP950', 0): '4 to 5 hours, the first dump is read twice', ('27GP95R', 1): '50 minutes'}.get((i['model'], reference(i['model']) is not None), '1.5 hours, the first dump is read twice'))
    if not yes:
        try: r = input('Press Enter to start, or type anything to stop: ')
        except EOFError: r = 'no'
        if r: raise L.Err('stopped, nothing was read')
    def stop(*_): raise KeyboardInterrupt
    for s in (signal.SIGTERM, signal.SIGHUP): signal.signal(s, stop)
    keep = subprocess.Popen(['caffeinate', '-ims', '-w', str(os.getpid())])
    try: return 0 if dump(m, i, a[0], lambda t: print(t, flush=True)) else 1
    finally: keep.terminate()
if __name__ == '__main__':
    try: sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt: print('\nSTOPPED by you. Finished blocks are saved; run the same command again to continue.'); sys.exit(130)
    except (L.Err, OSError) as e: 
        print('STOPPED:', e); p = [x for x in sys.argv if x != '--yes'][-1] + '.part'
        if p and os.path.exists(p): print('%d of 256 blocks are saved. To continue, run the same command again.' % (os.path.getsize(p) // B))
        sys.exit(1)
