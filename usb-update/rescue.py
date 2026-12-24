#!/usr/bin/env python3
"""For a 27GP95R that no longer starts: waits until its USB device appears, even briefly, and at once selects the original
firmware in bank A. Changes only the boot byte. Skips the 4-minute check, so use it only if bank A was checked before.

  python3 rescue.py --yes-write [MINUTES]     then plug the monitor's power in
"""
import sys, time, lgflash as L
def rescue(m, header, log=print):
    m.enter(); old = m.rdsafe(L.BOOT, 1)[0]; log('flash chip %s, boot byte %02x' % (m.jedec.hex(), old))
    if m.rdsafe(0x11000, 32) != header: raise L.Err('bank A is not the original 27GP95R firmware; nothing changed')
    if old == 0: log('bank A is already selected'); return
    if old not in (0x01, 0xff): raise L.Err('unexpected boot byte %02x; nothing changed' % old)
    m.unprotect()
    for t in range(5):
        m.boot_byte(0)
        if m.rdsafe(L.BOOT, 1)[0] == 0: log('boot byte %02x -> 00: the original firmware is selected' % old); return
    raise L.Err('boot byte not confirmed')
def main(a):
    if '--yes-write' not in a: print(__doc__); return 2
    header = L.load(L.os.path.dirname(L.os.path.abspath(__file__)) + '/MODEL_27GP95R_SV4.01_DV39_STOCK402.zip')[1][0x11000:0x11020]
    n = [x for x in a if x.isdigit()]; end = time.time() + 60 * int(n[0] if n else 15); last = ''; print('waiting for the monitor on USB', flush=True)
    while time.time() < end:
        try: h = L.Hid()
        except L.Err as e:
            if 'found 0' not in str(e) and str(e) != last: last = str(e); print(last, flush=True)
            time.sleep(.2); continue
        print(time.strftime('%T'), 'USB device found', flush=True); m = L.Monitor(h)
        try: rescue(m, header); print('Done. Unplug the monitor from power for 10 seconds.'); return 0
        except L.Err as e: print(time.strftime('%T'), 'try failed:', e, flush=True); time.sleep(.3)
        if 'nothing changed' in str(sys.exc_info()[1] or ''): return 1
    print('the monitor did not appear or could not be switched'); return 1
if __name__ == '__main__': sys.exit(main(sys.argv[1:]))
