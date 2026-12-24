#!/usr/bin/env python3
"""Read-only flash test: compares three small ranges with the dump in ../fw. The monitor needs a power cycle afterwards.
800000 is expected to differ once bank B has been written."""
import os,sys,time; import lgflash as L
m=L.Monitor(L.Hid()); i=m.info(); L.show(i); assert i['model']
D=open(os.path.dirname(os.path.abspath(__file__))+'/../fw/%s 1.bin'%i['model'].lower(),'rb').read()
try:
    for k in range(3):
        try: m.enter(); break
        except L.Err as e:
            print('attempt',k+1,'failed:',e,'| trace:',m.trace,flush=True); m.trace=[]
            if k==2: raise SystemExit('STOPPED, nothing read')
            try: m.leave()
            except L.Err as x: print('  leave:',x)
            time.sleep(1)
    print('trace',m.trace); print('flash mode OK, chip',m.jedec.hex(),flush=True)
    for a,n in((0x10000,0x4000),(0x34000,0x8000),(0x800000,0x4000)):
        t=time.time(); d=m.read_range(a,n); s=time.time()-t; bad=[k for k in range(n) if d[k]!=D[a+k]]
        print('%06x +%x: %s  %.1f s, %.1f KB/s'%(a,n,'IDENTICAL to dump' if not bad else '%d bytes differ, first at %06x: %s vs dump %s'%(len(bad),a+bad[0],d[bad[0]:bad[0]+8].hex(),D[a+bad[0]:a+bad[0]+8].hex()),s,n/1024/s),flush=True)
finally:
    try: m.leave(); print('left flash mode')
    except Exception as e: print('leave failed:',e)
