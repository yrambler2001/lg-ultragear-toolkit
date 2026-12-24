#!/usr/bin/env python3
"""Lower the minimum brightness of an LG 27GP950 or 27GP95R over its USB cable.

  python3 patch.py status             which monitor and firmware is connected (changes nothing)
  python3 patch.py                    patch it: brightness 0 = LED current 0 (probably no light at all)
  python3 patch.py --dim 24           patch it: brightness 0 = about 10% of the original minimum
  python3 patch.py --fine             patch it: 0 = no light and much finer steps just above 0
  python3 patch.py --cmd              like --fine, and adds a command for very fine control from the Mac: ddc.py light
  python3 patch.py restore            go back to the original firmware
  python3 patch.py build 27GP950      only build the package, no monitor needed (also takes --dim)

--dim K: LED current = K + 8 x brightness, at most 255 (255 = original). K is 0 to 127.
--fine:  LED current = K + brightness x brightness instead.
Every change to a monitor is explained first and must be confirmed by typing the model name.
"""
import argparse, glob, os, subprocess, sys
import lgflash as L
HERE = os.path.dirname(os.path.abspath(__file__)) + '/'
VER = {('27GP95R', 0): '4.12', ('27GP95R', 24): '4.13', ('27GP950', 0): '4.10', ('27GP950', 24): '4.09'}
FADE = {'27GP95R': '4.15', '27GP950': '4.08'}; OTHER = {'27GP95R': '4.14', '27GP950': '4.11'}; STOCK = {'27GP95R': (4, 2), '27GP950': (4, 7)}
APPS = 'BetterDisplay|OnScreen Control|MonitorControl'
# mode: DIM, FINE or FADE
def version(model, dim, mode='DIM'): return FADE[model] if mode == 'FADE' else OTHER[model] if mode == 'FINE' else VER.get((model, dim), OTHER[model])
def package(model, dim, mode='DIM'):
    """finds or builds the package; load() checks it, including what the boot loader will read"""
    pat = HERE + 'MODEL_%s_SV%s_*_MIN20_%s%d.zip' % (model, version(model, dim, mode), mode, dim); f = glob.glob(pat)
    if not f:
        print('building the package for the %s ...' % model, flush=True)
        r = subprocess.run([sys.executable, HERE + 'make_package.py', model, '--level', '20', '--dim', str(dim), '--version', version(model, dim, mode)] + {'DIM': [], 'FINE': ['--fine'], 'FADE': ['--fine', '--cmd']}[mode], capture_output=True, text=True)
        f = glob.glob(pat)
        if r.returncode or not f: raise L.Err('building failed: ' + (r.stdout + r.stderr)[-500:])
    m, img, res = L.load(f[0]); assert m == model; return f[0], img, res
def confirm(model, ask):
    if ask('Type %s to continue, anything else to stop: ' % model).strip().upper() != model: raise L.Err('stopped, nothing was changed')
def apps_closed():
    r = subprocess.run(['pgrep', '-lx', APPS], capture_output=True, text=True).stdout.strip()
    if r: raise L.Err('close this first, it can disturb the update: ' + r)
END = 'Now unplug the POWER CABLE of the monitor for 10 seconds (the power button is not enough).'
def patch(m, i, dim, ask=input, log=print, mode='DIM'):
    model = i['model']; f, img, res = package(model, dim, mode); v = tuple(map(int, version(model, dim, mode).split('.')))
    again = i['spare_bank'] == 1; tag = L.gate(i, model, res, 1 if again else 2)
    log('\nMonitor: %s, running %d.%02d\nPackage: %s' % (model, *i['version'], os.path.basename(f)))
    log('- The original firmware stays in bank A. The patched one goes to bank B, every block is verified.\n- Takes about %d minutes. Keep the Mac awake and do not touch the monitor or its cables.' % ((24 if again else 21) if model == '27GP950' else 12 if again else 8))
    log('- Set the brightness to about 30 first.' + (' With --dim 0 the menu is probably dark at brightness 0.' if dim < 8 else ''))
    log('- If the monitor does not start afterwards, it does NOT go back by itself. You then need ../pico-flasher or a programmer.\n')
    confirm(model, ask)
    try: m.enter(); (L.rewrite if again else L.flash)(m, img, tag, log)
    finally: m.leave()
    log('\nDone. %s\nAfterwards "python3 patch.py status" must say version (%d, %d).' % (END, *v))
def restore(m, i, ask=input, log=print):
    if not i['model']: raise L.Err('unknown monitor')
    if i['spare_bank'] == 2: log('Bank A is selected already: nothing to do.'); return
    log('\nThis selects the original firmware in bank A again. It is checked first, about 4 minutes. The patched one stays in bank B.\n'); confirm(i['model'], ask)
    try: m.enter(); L.switch_old(m, log)
    finally: m.leave()
    log('\nDone. ' + END)
def main(a):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('what', nargs='?', default='patch', choices=['patch', 'status', 'restore', 'build']); p.add_argument('model', nargs='?', choices=list(STOCK)); p.add_argument('--dim', type=int, default=0); p.add_argument('--fine', action='store_true'); p.add_argument('--cmd', action='store_true'); a = p.parse_args(a); mode = 'FADE' if a.cmd else 'FINE' if a.fine else 'DIM'
    if a.cmd and a.dim: raise L.Err('--cmd does not work together with --dim')
    if not 0 <= a.dim <= 127: raise L.Err('--dim must be 0 to 127')
    if a.what == 'build':
        if not a.model: raise L.Err('say which model: 27GP950 or 27GP95R')
        print(package(a.model, a.dim, mode)[0]); return 0
    if a.what != 'status': apps_closed()
    m = L.Monitor(L.Hid()); i = m.info(); L.show(i)
    if not i['model']: raise L.Err('this firmware version is not supported')
    print('firmware: ' + ('original' if i['version'] == STOCK[i['model']] else 'patched') + ', selected bank: ' + ('B' if i['spare_bank'] == 1 else 'A'))
    if a.what == 'status': return 0
    keep = subprocess.Popen(['caffeinate', '-dims', '-w', str(os.getpid())])
    try: (restore(m, i) if a.what == 'restore' else patch(m, i, a.dim, mode=mode)); return 0
    finally: keep.terminate()
if __name__ == '__main__':
    try: sys.exit(main(sys.argv[1:]))
    except L.Err as e: print('STOPPED:', e); sys.exit(1)
    except KeyboardInterrupt: print('\nSTOPPED by you. If blocks were already being written, run it again before you restart the monitor.'); sys.exit(1)
