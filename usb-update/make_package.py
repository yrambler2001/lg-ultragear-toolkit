#!/usr/bin/env python3
"""Build a modified firmware package for lgflash.py (or LG OnScreen Control). Works offline, never touches a monitor.

  python3 make_package.py 27GP95R --level 5                     0% brightness level 5 (stock: 20, 100% is 109)
  python3 make_package.py 27GP95R --level 5 --version 4.13      also report 4.13, to see which firmware runs
  python3 make_package.py 27GP95R --level 20 --dim 0 --version 4.12
                                                                LED current = 8 x brightness, at most 255: no light at brightness 0,
                                                                full brightness from about 32% up
                                                                add --fine: LED current = brightness x brightness, finer steps near 0
                                                                --dim 0 --fine: also adds DDC commands E0 and E1, see ddc.py precise;
                                                                leave them out with --no-additional-precise-ddc-command
                                                                without --version the monitor keeps reporting the original version
  python3 make_package.py 27GP95R --level 5 --current 64        test: also lower the driver's second value (likely LED
                                                                current, stock 255) at every brightness
  python3 make_package.py 27GP95R --flat --version 4.15         test: 0-100% almost the same level
  python3 make_package.py 27GP950 --curve 5,50,95,109           set all four points (0, 30, 80, 100%)

Starts from your dump, ../fw/27gp950.bin or ../fw/27gp95r.bin (made with dump_usb.py), or from an unmodified ..._STOCK*.zip in this folder. Needs node (uses ../unpack.js and ../pack.js).
--level and --curve change curves 0 and 2 (normal SDR modes); add --all-curves to lower 0% of curves 3-5 (HDR etc.) too.

The table that counts is the one for the panel LM270WR8-SSA1. The firmware copies it over the general table (0x154 bytes
later, 255/400/1511/2308) at every start, so changing the general table has no effect.
"""
import argparse, glob, hashlib, os, shutil, struct, subprocess, sys, tempfile
import lgflash as L
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
# offset of the table and of the "minor version" instruction in the unpacked program
M = {'27GP950': dict(curve=0x21dedc, ver=0x9ec2e, cur=0xd6dfa, get=0x29e4bc, minor=7, custom=(8, 11), pack='SV{v}_DV51_NV6.07'),
     '27GP95R': dict(curve=0x21bedc, ver=0x9ec86, cur=0xd6e40, get=0x29e514, minor=2, custom=(12, 15), pack='SV{v}_DV39')}
def dim_code(pc, get, k, fine=False):
    """26 bytes for the start of the backlight update. r11 = work area, get = "read brightness" (returns 0-100 in r3)"""
    last = int((255 - k) ** .5) if fine else (255 - k) // 8                                                        # last brightness where k + 8 x brightness fits in a byte
    return b''.join([
        (0xe4000000 | (get - pc) * 2 & 0x3ffffff).to_bytes(4, 'big'),            # jal    get
        bytes.fromhex('ec6b019d'),                                               # sh     0x19c,r11,r3       as before
        bytes.fromhex('41431b' if fine else '4d4318'),                           # mul r10,r3,r3  or  slli r10,r3,3
        bytes([0x1d, 0x4a, k]),                                                  # addi   r10,r10,k
        (0x17 << 18 | 3 << 13 | last << 5 | 0x13).to_bytes(3, 'big'),            # sfleui r3,last
        bytes.fromhex('200015'),                                                 # bf     +5 (skip the next instruction)
        bytes.fromhex('995f'),                                                   # movi   r10,-1
        bytes.fromhex('f94b021c')])                                              # sb     0x21c,r11,r10      as before
# --- the custom DDC command E0 (--dim 0 --fine): level and LED current in one 16-bit number, level x 256 + current. 0 = normal brightness.
# work = "send to the LED driver" function that runs on every backlight update, room = a menu page that nothing in the firmware uses,
# var = two bytes of RAM that nothing else uses, cleared at every start; st = 14 more
# --- E1: brightness with decimals, 0 (dark) to 10000 (100.00), same light as the slider at whole numbers; the monitor fades there by itself.
# 65535 = fade back to normal brightness. Get answers with maximum 10000, which is how the tools recognise this firmware.
# One update (20 ms) sends only one number to the LED driver, so the fade changes only one of the two per update.
CMD, FADE, MAX, OFF = 0xe0, 0xe1, 109 * 255, 0xffff                  # level x current may not exceed the original SDR maximum
X = {'27GP95R': dict(set=0x2a1b0e, get=0x2a203d, sum=0x2a0a1a, work=0x2dc623, room=0x2c19fa, size=1714, var=0x53e71e, st=0x53f564),
     '27GP950': dict(set=0x2a1ab6, get=0x2a1fe5, sum=0x2a09c2, work=0x2dc5dd, room=0x2c19ac, size=1714, var=0x54076e, st=0x5415b4)}
class Asm:
    """just the AEON R2 instructions needed here"""
    def __init__(s, pc): s.pc, s.items, s.lab = pc, [], {}
    def at(s, name): s.lab[name] = s.pc
    def _(s, n, f): s.items.append((s.pc, n, f)); s.pc += n
    def r3(s, op, d, a, low): s._(3, lambda pc: op << 18 | d << 13 | a << 8 | low)
    def r4(s, op, d, a, low): s._(4, lambda pc: op << 26 | d << 21 | a << 16 | low & 0xffff)
    def r2(s, op, d, low): s._(2, lambda pc: op << 10 | d << 5 | low & 31)
    def lbz(s, d, o, a): s.r3(4, d, a, o) if o < 256 else s.r4(0x3c, d, a, o)
    def sb(s, o, a, v): s.r3(6, v, a, o) if o < 256 else s.r4(0x3e, v, a, o)
    def lhz(s, d, o, a): s.r4(0x3a, d, a, o | 1)
    def sh(s, o, a, v): s.r4(0x3b, v, a, o | 1)
    def sw(s, o, a, v): s.r3(3, v, a, o)
    def lwz(s, d, o, a): s.r3(3, d, a, o | 2)
    def ori(s, d, a, i): s.r3(0x14, d, a, i) if i < 256 else s.r4(0x32, d, a, i)
    def mul(s, d, a, b): s.r3(0x10, d, a, b << 3 | 3)
    def divu(s, d, a, b): s.r3(0x10, d, a, b << 3 | 1)
    def sub(s, d, a, b): s.r3(0x10, d, a, b << 3 | 5)
    def andi(s, d, a, i): s.r3(0x15, d, a, i)
    def addr(s, d, x): s.movhi(d, x + 0x8000 >> 16); s.r4(0x3f, d, d, x)
    def slli(s, d, a, i): s.r3(0x13, d, a, i << 3)
    def srli(s, d, a, i): s.r3(0x13, d, a, i << 3 | 1)
    def addi(s, d, a, i): s.r3(7, d, a, i & 255)
    def addl(s, d, a, i): s.r4(0x3f, d, a, i)
    def add(s, d, a): s.r2(0x23, d, a)
    def mov(s, d, a): s.r2(0x22, d, a)
    def movi(s, d, i): s.r2(0x26, d, i)
    def movhi(s, d, i): s._(4, lambda pc: 0x30 << 26 | d << 21 | i << 5 | 1)
    def ret(s): s._(2, lambda pc: 0x8529)
    def _j(s, t, low): s._(4, lambda pc: 0x39 << 26 | (t - pc) * 2 & 0x3fffffe | low)
    def jal(s, t): s._j(t, 0)
    def j(s, t): s._j(t, 1)
    def _b4(s, a, b, l, low): s._(4, lambda pc: 0x35 << 26 | a << 21 | b << 16 | (s.lab[l] - pc << 3) & 0xffff | low)
    def beq(s, a, b, l): s._b4(a, b, l, 2)
    def bne(s, a, b, l): s._b4(a, b, l, 6)
    def bgtu(s, a, b, l): s._b4(a, b, l, 5)
    def _b3(s, a, l, low):
        def f(pc): o = s.lab[l] - pc; assert -128 <= o < 128, l; return 8 << 18 | a << 13 | (o & 255) << 2 | low
        s._(3, f)
    def bleu(s, a, b, l): s._b4(a, b, l, 1)
    def beqz(s, a, l): s._b3(a, l, 0)
    def bnez(s, a, l): s._b3(a, l, 2)
    def code(s): return b''.join(f(pc).to_bytes(n, 'big') for pc, n, f in s.items)
def cmd_code(x):
    a = Asm(x['room']); hi, lo = x['var'] + 0x8000 >> 16, x['var'] & 0xffff; assert lo % 2 == 0 and x['st'] % 4 == 0
    T, A, PEND, PH, I, POS = 0, 2, 4, 6, 8, 12                                                  # st: wanted light, 0 off / 1 new / 2 running, next current, light now
    a.movi(3, 0); a.ret()                                                       # the unused page itself, now does nothing
    a.at('set')                                                                 # r3 = message: [3] code, [4] high byte, [5] low byte
    a.lbz(7, 3, 3); a.ori(6, 0, CMD); a.beq(7, 6, 'pair'); a.ori(6, 0, FADE); a.beq(7, 6, 'light'); a.j(x['set'])
    a.at('pair')
    a.lbz(6, 4, 3); a.lbz(5, 5, 3); a.mul(7, 6, 5); a.ori(4, 0, MAX); a.bgtu(7, 4, 'setend')      # too bright: ignore
    a.slli(6, 6, 8); a.add(6, 5); a.addr(4, x['st']); a.sh(A, 4, 0); a.movhi(7, hi); a.sh(lo, 7, 6)   # one 16-bit store, so both always belong together
    a.at('setend'); a.ret()
    a.at('level')                                                               # r3 = whole slider position -> r3 = level, rounded like the original firmware
    a.ori(4, 0, 255); a.mul(3, 3, 4); a.addi(3, 3, 51); a.ori(5, 0, 100); a.divu(3, 3, 5); a.ori(5, 0, 1000); a.mul(3, 3, 5); a.addl(3, 3, 128); a.divu(3, 3, 4)
    a.ori(4, 0, 300); a.bleu(4, 3, 'lv2'); a.ori(5, 0, 30); a.mul(3, 3, 5); a.addl(3, 3, 151); a.divu(3, 3, 4); a.addi(3, 3, 20); a.ret()
    a.at('lv2'); a.ori(5, 0, 800); a.bleu(5, 3, 'lv3'); a.sub(3, 3, 4); a.ori(5, 0, 45); a.mul(3, 3, 5); a.addl(3, 3, 251); a.ori(5, 0, 500); a.divu(3, 3, 5); a.addi(3, 3, 50); a.ret()
    a.at('lv3'); a.sub(3, 3, 5); a.ori(5, 0, 14); a.mul(3, 3, 5); a.addi(3, 3, 101); a.ori(5, 0, 200); a.divu(3, 3, 5); a.addi(3, 3, 95); a.ret()
    a.at('light')
    a.lbz(6, 4, 3); a.lbz(5, 5, 3); a.slli(6, 6, 8); a.add(6, 5); a.movi(3, 0); a.ori(4, 0, OFF); a.beq(6, 4, 'lset')
    a.ori(4, 0, 10000); a.bgtu(6, 4, 'setend'); a.movi(3, 1); a.beq(6, 0, 'lset')
    a.addi(1, 1, -20)
    for k, q in enumerate((9, 10, 11, 12)): a.sw(4 * k, 1, q)
    a.mov(10, 6); a.ori(4, 0, 100); a.divu(11, 6, 4); a.ori(5, 0, 99); a.bleu(11, 5, 'b1'); a.mov(11, 5)
    a.at('b1'); a.mov(3, 11); a.jal(a.lab['level']); a.mov(12, 3); a.mov(3, 11); a.addi(3, 3, 1); a.jal(a.lab['level'])
    a.sub(3, 3, 12); a.ori(4, 0, 100); a.mul(5, 11, 4); a.sub(5, 10, 5); a.mul(3, 3, 5); a.mul(12, 12, 4); a.add(3, 12)       # r3 = 100 x level
    a.mov(5, 10); a.ori(4, 0, 1600); a.bleu(5, 4, 'b0'); a.mov(5, 4)
    a.at('b0'); a.mul(5, 5, 5); a.slli(5, 5, 8); a.ori(4, 0, 10000); a.divu(5, 5, 4); a.ori(4, 0, 65280); a.bleu(5, 4, 'b2'); a.mov(5, 4)       # r5 = 256 x current
    a.at('b2'); a.mul(3, 3, 5); a.addl(3, 3, 12800); a.ori(4, 0, 25600); a.divu(3, 3, 4); a.ori(4, 0, 20); a.bleu(4, 3, 'b3'); a.mov(3, 4)
    a.at('b3'); a.mov(6, 10)
    for k, q in enumerate((9, 10, 11, 12)): a.lwz(q, 4 * k, 1)
    a.addi(1, 1, 20)
    a.at('lset'); a.addr(4, x['st']); a.sh(POS, 4, 6); a.sh(T, 4, 3); a.ori(5, 0, 1); a.sh(A, 4, 5); a.ret()                      # T = light to reach, 1 = dark, 0 = normal
    a.at('get')                                                                 # r3 = message, r4 = answer; returns its length like the original
    a.lbz(7, 3, 3); a.ori(6, 0, CMD); a.beq(7, 6, 'gpair'); a.ori(6, 0, FADE); a.beq(7, 6, 'glight'); a.j(x['get'])
    a.at('gpair'); a.movhi(7, hi); a.lhz(7, lo, 7); a.ori(6, 0, OFF); a.beq(0, 0, 'mine')
    a.at('glight'); a.addr(5, x['st']); a.ori(7, 0, OFF); a.ori(6, 0, 10000); a.lhz(8, A, 5); a.beqz(8, 'mine'); a.lhz(7, POS, 5)
    a.at('mine'); a.addi(1, 1, -16); a.sw(8, 1, 7); a.sw(12, 1, 6); a.sw(4, 1, 9); a.sw(0, 1, 10); a.mov(10, 4); a.jal(x['get'])      # answers "unknown code"
    a.sb(3, 10, 0); a.lwz(7, 8, 1); a.sb(9, 10, 7); a.srli(7, 7, 8); a.sb(8, 10, 7); a.lwz(6, 12, 1); a.sb(7, 10, 6); a.srli(6, 6, 8); a.sb(6, 10, 6)     # value and maximum
    a.mov(3, 10); a.jal(x['sum']); a.sb(10, 10, 3); a.ori(3, 0, 8); a.lwz(10, 0, 1); a.lwz(9, 4, 1); a.addi(1, 1, 16); a.ret()
    a.at('work')                                                                # r3 = work area
    a.addr(4, x['st']); a.lhz(7, A, 4); a.bne(7, 0, 'fade')
    a.movhi(7, hi); a.lhz(5, lo, 7); a.srli(6, 5, 8); a.beq(6, 0, 'oldwork')    # r6 = level, 0 = command not in use
    a.at('use')                                                                 # show level r6, current r5
    a.sb(0x21c, 3, 5); a.lbz(5, 0x21c, 3)                                       # wanted current
    a.ori(4, 0, 255); a.sh(0x214, 3, 4); a.sh(0x216, 3, 4)                      # level: go there in one step
    a.lbz(4, 0x199, 3); a.beq(4, 5, 'zones')                                    # current: put the present value next to the wanted one,
    a.addi(7, 5, 1); a.bgtu(4, 5, 'near'); a.addi(7, 5, -1); a.at('near'); a.sb(0x199, 3, 7)      # the original code does the last step and sends it
    a.at('zones'); a.lhz(5, 0x1a0, 3); a.beqz(5, 'oldwork'); a.mov(4, 3)
    a.at('loop'); a.lhz(7, 0x1a2, 4); a.beqz(7, 'next'); a.sh(0x1a2, 4, 6)      # a zone that is off stays off
    a.at('next'); a.addi(4, 4, 2); a.addi(5, 5, -1); a.bnez(5, 'loop')
    a.at('oldwork'); a.j(x['work'])
    # --- one step of the fade. r10 = st, r11 level, r12 current, r13 light now, r14/r15 = level/current to reach, r16 = that light
    out = lambda: a.beq(0, 0, 'out')
    a.at('fade'); a.lhz(5, 0x1a0, 3); a.beqz(5, 'oldwork'); a.mov(4, 3)
    a.at('zl'); a.lhz(6, 0x1a2, 4); a.bnez(6, 'zf'); a.addi(4, 4, 2); a.addi(5, 5, -1); a.bnez(5, 'zl'); a.j(x['work'])        # backlight off
    a.at('zf'); a.addi(1, 1, -36)
    for k in range(9): a.sw(4 * k, 1, 10 + k)
    a.addr(10, x['st']); a.mov(14, 6); a.lbz(15, 0x21c, 3); a.ori(4, 0, 1); a.bne(7, 4, 'run')
    a.sh(PH, 10, 4); a.ori(4, 0, 2); a.sh(A, 10, 4); a.sh(PEND, 10, 0); a.lhz(11, 0xdc, 3); a.lbz(12, 0x199, 3); a.mul(13, 11, 12); a.beq(0, 0, 'go')    # start from what is lit now
    a.at('run'); a.movhi(7, hi); a.lhz(12, lo, 7); a.srli(11, 12, 8); a.andi(12, 12, 255); a.lwz(13, I, 10)
    a.at('go'); a.lhz(7, PEND, 10); a.beqz(7, 'np'); a.mov(12, 7); a.sh(PEND, 10, 0); out()        # level was lowered, now raise the current
    # the pair to reach: full current from the original minimum up (like the original), level 20 and less current below it
    a.at('np'); a.lhz(18, T, 10); a.beq(18, 0, 'have'); a.ori(14, 0, 20); a.movi(15, 0); a.bgtu(14, 18, 'have')
    a.ori(4, 0, 5100); a.bgtu(4, 18, 'dim')
    a.ori(5, 0, 255); a.mov(14, 18); a.addi(14, 14, 127); a.addi(14, 14, 127); a.divu(14, 14, 5); a.srli(15, 14, 1); a.add(15, 18); a.divu(15, 15, 14); a.bleu(15, 5, 'have'); a.mov(15, 5); a.beq(0, 0, 'have')
    a.at('dim'); a.ori(4, 0, 20); a.divu(15, 18, 4); a.srli(14, 15, 1); a.add(14, 18); a.divu(14, 14, 15)
    a.at('have'); a.movi(8, 0); a.bne(15, 0, 'h1'); a.movi(8, 1)                # r8 = 1: it shall be dark
    a.at('h1'); a.bne(12, 0, 'lit'); a.beq(8, 0, 'wake')
    a.beq(11, 14, 'd1'); a.mov(11, 14); out()
    a.at('d1'); a.beq(18, 0, 'done'); out()
    a.at('wake'); a.ori(4, 0, 20); a.beq(11, 4, 'c1'); a.mov(11, 4); out()      # from dark: level first, then current 1
    a.at('c1'); a.ori(12, 0, 1); a.ori(13, 0, 20); out()
    a.at('lit'); a.beq(8, 0, 'l1'); a.ori(14, 0, 20); a.ori(15, 0, 1)           # to dark: first to the lowest light
    a.at('l1'); a.mul(16, 14, 15); a.movi(17, 0); a.beq(13, 16, 'l3'); a.srli(4, 13, 4); a.addi(4, 4, 1); a.bgtu(13, 16, 'fall')     # r17 = 0 there, 1 rising, 2 dimming
    a.movi(17, 1); a.add(13, 4); a.bleu(13, 16, 'l3'); a.mov(13, 16); a.beq(0, 0, 'l3')       # light now: 1/16 closer to the goal
    a.at('fall'); a.movi(17, 2); a.sub(13, 13, 4); a.bgtu(13, 16, 'l3'); a.mov(13, 16)
    a.at('l3'); a.bne(11, 14, 'l4'); a.bne(12, 15, 'l4'); a.mov(13, 16); a.beq(8, 0, 'l5'); a.movi(12, 0); out()
    a.at('l5'); a.beq(18, 0, 'done'); out()
    a.at('l4'); a.lhz(7, PH, 10); a.ori(4, 0, 1); a.sub(7, 4, 7); a.sh(PH, 10, 7)             # r7 = every other time
    a.bgtu(15, 12, 'o1'); a.beq(12, 15, 'move'); a.bleu(14, 11, 'move'); a.beq(0, 0, 'opp')
    a.at('o1'); a.bleu(11, 14, 'move')
    a.at('opp')                                                                 # level and current have to go in opposite directions
    a.bne(13, 16, 'creep'); a.beq(18, 0, 'creep'); a.ori(4, 0, 16); a.bleu(4, 12, 'creep')    # small current and arrived: another pair with the same light is fine
    a.srli(5, 12, 1); a.add(5, 16); a.divu(5, 5, 12); a.ori(4, 0, 20); a.bgtu(4, 5, 'creep'); a.ori(4, 0, 40); a.bgtu(5, 4, 'creep'); a.mov(11, 5); out()
    a.at('creep'); a.ori(4, 0, 8); a.bgtu(4, 12, 'move'); a.beq(7, 0, 'move'); a.beq(17, 0, 'doc')            # the level creeps while the current does the work
    a.bgtu(15, 12, 'cu'); a.ori(4, 0, 2); a.bne(17, 4, 'move'); a.sub(5, 14, 11); a.bleu(5, 4, 'move'); a.beq(0, 0, 'doc')
    a.at('cu'); a.ori(4, 0, 1); a.bne(17, 4, 'move')
    a.at('doc'); a.bgtu(14, 11, 'lup'); a.addi(11, 11, -1); out()
    a.at('lup'); a.addi(11, 11, 1); out()
    a.at('move'); a.mul(7, 11, 12); a.bgtu(7, 13, 'less')
    a.bleu(15, 12, 'r2'); a.divu(5, 13, 11); a.mov(4, 12); a.addi(4, 4, 1); a.bgtu(5, 4, 'ra'); a.mov(5, 4)   # brighter: current first
    a.at('ra'); a.bleu(5, 15, 'rb'); a.mov(5, 15)
    a.at('rb'); a.mul(6, 11, 5); a.bleu(6, 16, 'rok'); a.bleu(6, 13, 'rok'); a.bne(13, 16, 'out')
    a.divu(6, 16, 5); a.bgtu(11, 6, 'n1'); a.mov(11, 14); a.beq(0, 0, 'n2')      # cannot be avoided: level down, then current up
    a.at('n1'); a.mov(11, 6); a.bgtu(11, 14, 'n2'); a.mov(11, 14)
    a.at('n2'); a.sh(PEND, 10, 5); out()
    a.at('rok'); a.mov(12, 5); a.bleu(6, 13, 'out'); a.add(13, 6); a.srli(13, 13, 1); out()
    a.at('r2'); a.bleu(14, 11, 'r3'); a.divu(5, 13, 12); a.mov(4, 11); a.addi(4, 4, 1); a.bgtu(5, 4, 'rc'); a.mov(5, 4)       # then the level
    a.at('rc'); a.bleu(5, 14, 'rd'); a.mov(5, 14)
    a.at('rd'); a.mov(11, 5); out()
    a.at('r3'); a.bne(12, 15, 'r4'); a.mov(11, 14); out()
    a.at('r4'); a.bne(7, 13, 'out')
    a.at('less'); a.bleu(11, 14, 'f2'); a.bleu(15, 12, 'fl'); a.ori(4, 0, 2); a.bne(17, 4, 'f2')              # darker: level first
    a.at('fl'); a.mov(5, 13); a.add(5, 12); a.addi(5, 5, -1); a.divu(5, 5, 12); a.mov(4, 11); a.addi(4, 4, -1); a.bleu(5, 4, 'fa'); a.mov(5, 4)
    a.at('fa'); a.bgtu(5, 14, 'fb'); a.mov(5, 14)
    a.at('fb'); a.mov(11, 5); out()
    a.at('f2'); a.bleu(12, 15, 'out'); a.mov(5, 13); a.add(5, 11); a.addi(5, 5, -1); a.divu(5, 5, 11); a.mov(4, 12); a.addi(4, 4, -1); a.bleu(5, 4, 'fc'); a.mov(5, 4)     # then the current
    a.at('fc'); a.bgtu(5, 15, 'fd'); a.mov(5, 15)
    a.at('fd'); a.mul(6, 11, 5); a.bleu(16, 6, 'fok'); a.bleu(13, 6, 'fok'); a.bne(13, 16, 'out')
    a.at('fok'); a.mov(12, 5); a.bleu(13, 6, 'out'); a.add(13, 6); a.srli(13, 13, 1); a.bgtu(13, 16, 'out'); a.mov(13, 16); out()
    a.at('done')                                                                # same as the original now: finished
    a.sh(A, 10, 0); a.movhi(7, hi); a.sh(lo, 7, 0)
    for k in range(9): a.lwz(10 + k, 4 * k, 1)
    a.addi(1, 1, 36); a.j(x['work'])
    a.at('out'); a.sw(I, 10, 13); a.slli(7, 11, 8); a.add(7, 12); a.movhi(4, hi); a.sh(lo, 4, 7); a.mov(6, 11); a.mov(5, 12)
    for k in range(9): a.lwz(10 + k, 4 * k, 1)
    a.addi(1, 1, 36); a.j(a.lab['use'])
    c = a.code(); assert len(c) <= x['size'] and len(c) == a.pc - x['room']; return c, a.lab
def add_cmd(b, model, B=0x203800):
    x = X[model]; c, lab = cmd_code(x); o = x['room'] - B
    for name, count in (('set', 2), ('get', 2), ('work', 1)):                    # turn every call of the original into a call of the new code
        n = 0
        for i in range(0x31e000 - B):
            if 0xe4 <= b[i] <= 0xe7:
                w = int.from_bytes(b[i:i+4], 'big')
                if w == 0xe4000000 | (x[name] - B - i) * 2 & 0x3ffffff: b[i:i+4] = (0xe4000000 | (lab[name] - B - i) * 2 & 0x3ffffff).to_bytes(4, 'big'); n += 1
        if n != count: raise L.Err('unexpected code: %d calls of %s' % (n, name))
    assert b[o:o+4] == bytes.fromhex('fc21ff5c'), 'unexpected code'; b[o:o+len(c)] = c
def patch(app, model, a):
    m, b, o = M[model], bytearray(app), M[model]['curve']; get = lambda i: struct.unpack_from('<4H', b, o + 8 * i)
    assert get(0) == get(2) == (20, 50, 95, 109) and get(3) == get(4) == get(5) == (20, 58, 135, 189) and get(1) == (45, 87, 173, 255), 'not a stock program'
    def put(i, c):
        if len(c) != 4 or not (0 < c[0] < c[1] < c[2] < c[3] <= get(i)[3]): raise L.Err('levels must rise, start above 0 and stay within the stock maximum %d: %s' % (get(i)[3], c))
        struct.pack_into('<4H', b, o + 8 * i, *c)
    if a.flat:
        for i in range(6): put(i, (60, 61, 62, 66))
    else:
        for i in (0, 2): put(i, a.curve or (a.level, *get(i)[1:]))
        if a.all_curves:
            for i in (3, 4, 5): put(i, ((a.curve or [a.level])[0], *get(i)[1:]))
    if a.current is not None:
        # "store ff in field 206" (never read) becomes "r10 = current"; r10 is then stored in field 21c, the driver's second value
        if not 16 <= a.current <= 255: raise L.Err('--current must be 16 to 255')
        c = m['cur']; assert b[c-2:c+4] == bytes.fromhex('995ff94b0206') and b[c+16:c+20] == bytes.fromhex('f94b021c'), 'unexpected code'
        b[c:c+4] = bytes([0xc9, 0x40, 0, a.current])
    if a.dim is not None:
        # drops the stores to field 206/207 (never read) and 21d (always set again before it is read, with 16 zones)
        if not 0 <= a.dim <= 127: raise L.Err('--dim must be 0 to 127')
        c = m['cur'] - 2; pc = c + 0x203800; old = bytes.fromhex('995ff94b0206f80b0207') + (0xe4000000 | (m['get'] - pc - 10) * 2 & 0x3ffffff).to_bytes(4, 'big') + bytes.fromhex('ec6b019df94b021cf80b021d')
        new = dim_code(pc, m['get'], a.dim, a.fine)
        assert len(new) == len(old) and b[c:c+len(old)] == old, 'unexpected code'; b[c:c+len(old)] = new
    if a.cmd: add_cmd(b, model)
    if a.version:
        maj, mi = map(int, a.version.split('.')); lo, hi = m['custom']
        if maj != 4 or not lo <= mi <= hi: raise L.Err('%s test versions must be 4.%02d to 4.%d (the tools tell the models apart by version)' % (model, lo, hi))
        assert b[m['ver']:m['ver'] + 2] == bytes([0x98, 0xe0 | m['minor']]); b[m['ver'] + 1] = 0xe0 | mi
    return bytes(b)
# the original firmware the patch was made for: SHA-256 of the program in bank A, resource version, where the resources are
ORIGINAL = {'27GP95R': ('4.02', 'fb88e3799c802e1e8bc252fdee6b6c5e6d148a5e8d57f57458aef71d2c1645af', '1.00', 0x1b0000),
            '27GP950': ('4.07', 'af2f44c02033043b9e578222c22a35235a607c1a402be51a00615d92e5ff758a', '2.0c', 0x9a0000)}
def dump_file(model): return next((p for p in (HERE + '/../fw/%s%s.bin' % (model.lower(), x) for x in ('', ' 1')) if os.path.exists(p)), None)
def from_dump(d, model):
    """dump of the 16 MB chip -> the image LG's update would contain. Also works with a dump of a patched monitor, the original is still in bank A"""
    ver, sha, res, at = ORIGINAL[model]
    if len(d) != 0x1000000: raise L.Err('the dump must have 16 MB, this one has %d bytes' % len(d))
    if hashlib.sha256(d[0x11000:0x1b0000]).hexdigest() != sha: raise L.Err('bank A in the dump is not the firmware %s of the %s. The patch was made for exactly that version and must be updated for any other one' % (ver, model))
    r = d[:0x10000] + bytes(0x1000) + d[0x11000:0x1b0000] + d[at:at + 0x584ed8]; return r + L.crc(r).to_bytes(4, 'big')
def original(model):
    """(image, STOCK package or None)"""
    z = glob.glob(HERE + '/MODEL_%s_*STOCK*.zip' % model)
    if len(z) > 1: raise L.Err('more than one STOCK package for the ' + model)
    if z: return L.load(z[0])[1], z[0]
    p = dump_file(model)
    if not p: raise L.Err('the original firmware is missing. First dump it from your monitor:\n  python3 dump_usb.py %s ../fw/%s.bin' % (model, model.lower()))
    img = from_dump(open(p, 'rb').read(), model); L.check(img, model); return img, None
def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter); p.add_argument('model', choices=M)
    g = p.add_mutually_exclusive_group(required=True); g.add_argument('--level', type=int); g.add_argument('--curve', type=lambda s: tuple(map(int, s.split(',')))); g.add_argument('--flat', action='store_true'); q = p.add_mutually_exclusive_group()
    p.add_argument('--all-curves', action='store_true'); p.add_argument('--version'); q.add_argument('--current', type=int); q.add_argument('--dim', type=int); p.add_argument('--fine', action='store_true'); p.add_argument('--no-additional-precise-ddc-command', action='store_true', dest='plain'); p.add_argument('--out'); a = p.parse_args(); m = M[a.model]
    if a.fine and a.dim is None: raise L.Err('--fine needs --dim')
    a.cmd = a.fine and a.dim == 0 and not a.plain                                   # with our DDC commands
    tag = 'FLATTEST' if a.flat else 'MIN%d' % (a.level if a.level is not None else a.curve[0]) + ('' if a.current is None else '_CUR%d' % a.current) + ('' if a.dim is None else '_%s%d' % ('FADE' if a.cmd else 'FINE' if a.fine else 'DIM', a.dim)); v = a.version or '4.%02d' % m['minor']
    out = a.out or '%s/MODEL_%s_%s_%s.zip' % (HERE, a.model, m['pack'].format(v=v), tag)
    if os.path.exists(out): raise L.Err('already exists: ' + out)
    img, stock = original(a.model); pw = a.model + '!LGdasusodkug!@#'
    with tempfile.TemporaryDirectory() as t:
        open(t + '/full.bin', 'wb').write(img.ljust(0x1000000, b'\xff')); run = lambda *c: subprocess.run(c, check=True, stdout=subprocess.DEVNULL)
        run('node', ROOT + '/unpack.js', '-o', t + '/un', t + '/full.bin'); d = glob.glob(t + '/un/*/')[0]; f = d + 'main_app/main_app.bin'
        app = open(f, 'rb').read(); new = patch(app, a.model, a); open(f, 'wb').write(new)
        run('node', ROOT + '/pack.js', '-o', t + '/pk', '--base', t + '/full.bin', d); r = open(glob.glob(t + '/pk/*.bin')[0], 'rb').read()[:len(img)]
        L.check(r, a.model); assert r[:0x10000] == img[:0x10000] and r[0x1b0000:-4] == img[0x1b0000:-4] and L.app(r) == new
        if stock: run('/usr/bin/unzip', '-q', '-P', pw, stock, '-d', t + '/z')
        else:                                                                    # only the scaler, enough for our tools
            os.makedirs(t + '/z/images/Scaler'); open(t + '/z/images/Scaler/original.bin', 'wb').close()
            open(t + '/z/images.txt', 'w').write('img=images/Scaler/original.bin\narea=\nver=%s\nres=%s\n' % (ORIGINAL[a.model][0], ORIGINAL[a.model][2]))
        old = glob.glob(t + '/z/images/Scaler/*.bin')[0]; os.remove(old)
        nm = '%s_MSTAR_MST9W00V4_V%s_0x%08X_%s.bin' % (a.model, v, sum(r) & 0xffffffff, tag.lower()); open(os.path.dirname(old) + '/' + nm, 'wb').write(r)
        x = open(t + '/z/images.txt', newline='').read(); ov = x.split('ver=')[1].split()[0]; x = x.replace(os.path.basename(old), nm).replace('ver=' + ov, 'ver=' + v, 1); open(t + '/z/images.txt', 'w', newline='').write(x)
        subprocess.run(['zip', '-q', '-X', '-D', '-P', pw, '-r', t + '/o.zip', 'images', 'images.txt'], cwd=t + '/z', check=True); L.load_as(t + '/o.zip', a.model); shutil.move(t + '/o.zip', out)
    print('%s\n%d bytes of the unpacked program changed, checksums OK. NOT tested on a monitor.' % (out, sum(x != y for x, y in zip(app, new))))
if __name__ == '__main__':
    try: main()
    except L.Err as e: print('STOPPED:', e); sys.exit(1)
