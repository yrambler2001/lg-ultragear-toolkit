#!/usr/bin/env node
'use strict';
/*
 * Splits a flash dump into the programs it contains, each with its CPU and load address.
 * Used by bin2src.sh:  node parts.js dump.bin outDir   -> <part>.bin files and parts.tsv
 *
 * parts.tsv columns: name, language, load address, code end, setup arguments for SetupPart.java
 */
const fs = require('fs');
const path = require('path');
const { inflateAt, findBanks, APP_HDR } = require('../unpack.js');

const AEON = 'AEON:LE:32:R2', I8051 = '8051:BE:16:default';
const h = (n) => '0x' + n.toString(16);
const [file, out] = process.argv.slice(2);
if (!out) { console.error('usage: node parts.js dump.bin outDir'); process.exit(2); }
const buf = fs.readFileSync(file), parts = [];
const fail = (m) => { console.error('Error: ' + m); process.exit(1); };
const blank = (v) => v === 0 || v === 0xff;
const trimEnd = (from, to) => { while (to > from && blank(buf[to - 1])) to--; return to; };
// Reset code of every AEON image, at +0x100.
const isReset = (o) => buf.readUInt32BE(o) === 0x506001c0;

const MMIO = 'block:mmio:0xa0000000:0x400000:v', SRAM = 'block:sram:0xb0000000:0x40000:';
function add(name, lang, base, data, codeEnd, setup) {
  parts.push({ name, lang, base, data, codeEnd: codeEnd ?? base + data.length, setup });
}

function scaler(banks) {
  // Boot chain, shared by the banks
  add('pm_boot_8051', I8051, 0, buf.subarray(0, trimEnd(0, 0x100)), null, ['entry:0x0:reset']);
  if (isReset(0x100)) {
    const end = trimEnd(0x2000, 0x7100);
    add('boot_stage1', AEON, 0, buf.subarray(0, end), end, ['entry:0x100:reset', MMIO, SRAM]);
    const src = stage2Source(end);
    if (!src) console.warn('warning: boot stage 2 not found');
    else {
      add('boot_stage2', AEON, src.dst, buf.subarray(src.flash, src.flash + src.size), null,
        [`entry:${h(src.dst)}:entry`, MMIO, SRAM, `file:flash:0x0:${h(end)}:${path.resolve(file)}`]);
    }
  }
  for (const { name, base } of banks) {
    const p = name ? name + '_' : '', b = buf.subarray(base), u = (o) => b.readUInt32LE(APP_HDR + o);
    for (const [n, o, lim] of [['pm51', 0x11080, 0x20000], ['mcu2_8051', 0x21080, 0x31000]]) {
      if (b[o] === 0x02) add(p + n, I8051, 0, buf.subarray(base + o, trimEnd(base + o, base + lim)), null, ['vectors8051']);
    }
    // Main program: the loader copies the uncompressed head to the RAM base and inflates the body behind it.
    const start = u(0), ram = u(4), end = u(0xc);
    let app = null;
    for (let o = start + 0x3800; o < end && !app; o += 16) app = b.readUInt32LE(o) ? inflateAt(b, o, end) && { o, ...inflateAt(b, o, end) } : null;
    if (!app) fail(`${p}main program not found`);
    const image = Buffer.concat([b.subarray(start, app.o), app.data]);
    const top = ram + image.length;
    add(p + 'main', AEON, ram, image, null,
      [`entry:${h(ram + 0x100)}:reset`, `block:bss:${h(top)}:${h(0x1000000 - top)}:`, MMIO, SRAM]);
    // HDCP processor: 8-byte header, then an image for 0xa00000. A bank hit by an update has other data here.
    const s = base + 0x1b0008;
    if (isReset(s + 0x100)) {
      const e = trimEnd(s, base + 0x1c8000);
      add(p + 'secu_r2', AEON, 0xa00000, buf.subarray(s, e), null,
        ['entry:0xa00100:reset', `block:ram:${h(0xa00000 + e - s)}:${h(0x100000 - (e - s))}:`, MMIO, SRAM]);
    }
  }
}

// Constants built by b.movhi + b.addi/b.ori: [{ at, reg, value }]
function addressPairs(b) {
  const list = [];
  for (let i = 0; i + 8 <= b.length; i++) {
    if (b[i] >> 2 !== 0x30 || (b[i + 3] & 31) !== 1) continue;
    const w = b.readUInt32BE(i), reg = (w >>> 21) & 31, hi = (w >>> 5) & 0xffff;
    for (let k = i + 4; k + 4 <= b.length && k < i + 24; k++) {
      const op = b[k] >> 2;
      if ((op !== 0x3f && op !== 0x32) || (b.readUInt16BE(k) & 31) !== reg) continue;
      const lo = b.readUInt16BE(k + 2);
      list.push({ at: i, reg, value: (hi * 0x10000 + (op === 0x3f && lo & 0x8000 ? lo - 0x10000 : lo)) >>> 0 });
      break;
    }
  }
  return list;
}

// Stage 1 calls copy(r3 = DRAM address, r4 = flash address, r5 = size).
function stage2Source(end) {
  const p = addressPairs(buf.subarray(0, end));
  const i = p.findIndex((x, k) => x.reg === 3 && x.value === 0x1000100 && p[k + 1]?.reg === 4 && p[k + 2]?.reg === 5
    && p[k + 2].at - x.at < 32);
  return i < 0 ? null : { dst: 0x1000100, flash: p[i + 1].value, size: p[i + 2].value };
}

// The end of these images is the initial contents of SRAM. Its size is where the startup code begins to
// clear memory, and it ends at the image end rounded up to 16 bytes. Only used if code pointers hit strings in it.
function sramData(image) {
  const pairs = addressPairs(image), clear = pairs.find((p) => p.at > 0x100 && p.at < 0x200 && p.reg === 3 && p.value >= 0xb0000000);
  if (!clear) return null;
  const size = clear.value - 0xb0000000, src = ((image.length + 15) & ~15) - size;
  if (size === 0 || src < 0x1000) return null;
  let strings = 0;
  for (const t of new Set(pairs.map((p) => p.value))) {
    if (t < 0xb0000000 || t >= clear.value) continue;
    const o = t - 0xb0000000 + src;
    let k = o;
    while ((image[k] >= 0x20 && image[k] < 0x7f) || image[k] === 10 || image[k] === 13) k++;
    if (image[o - 1] === 0 && k - o >= 3 && image[k] === 0) strings++;
  }
  if (!strings) return null; // chip 2 main: the image ends in code
  // Jump tables in that data hold absolute code addresses, which give the load address (0 or 0xffc00000).
  let high = 0, low = 0;
  for (let o = src; o + 4 <= Math.min(src + size, image.length); o += 4) {
    const v = image.readUInt32LE(o);
    if (v > 0xffc01000 && v < 0xffc00000 + image.length) high++;
    if (v > 0x1000 && v < image.length) low++;
  }
  return { src, size, strings, base: high > 16 && high > low / 4 ? 0xffc00000 : 0 };
}

function video() {
  for (const [name, at, lim] of [['main', 0, 0x8ff00], ['secu_r2', 0x90000, 0x9fe00], ['boot', 0xa0000, 0xb0000]]) {
    if (!isReset(at + 0x100)) continue;
    const image = buf.subarray(at, trimEnd(at, lim)), d = sramData(image);
    const base = d ? d.base : 0;
    add(name, AEON, base, image, null, [`entry:${h(base + 0x100)}:reset`, MMIO,
      ...(d ? [`copy:sram_data:0xb0000000:${h(base + d.src)}:${h(d.size)}`] : []),
      `block:sram:${h(0xb0000000 + (d ? d.size : 0))}:${h(0x40000 - (d ? d.size : 0))}:`]);
    if (d) console.log(`  ${name}: initial SRAM data at ${h(d.src)}, ${h(d.size)} bytes, ${d.strings} string pointers match, load address ${h(d.base)}`);
  }
}

const banks = findBanks(buf);
if (banks.length) scaler(banks);
else if (buf.includes('HDCPHandler_EnableHdcpTxOnHDMI')) video();
else fail(`${file}: not a known LG scaler or video chip dump`);

fs.mkdirSync(out, { recursive: true });
fs.writeFileSync(path.join(out, 'parts.tsv'), parts.map((p) => {
  fs.writeFileSync(path.join(out, p.name + '.bin'), p.data);
  return [p.name, p.lang, h(p.base), h(p.codeEnd), ...p.setup].join('\t');
}).join('\n') + '\n');
