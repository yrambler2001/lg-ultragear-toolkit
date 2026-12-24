#!/usr/bin/env node
'use strict';
/*
 * Rebuilds flash images from the folders made by unpack.js.
 *
 *   node pack.js [-o outDir] [--base original.bin] [unpackedChipDir ...]
 *
 * Defaults: every chip folder in ./unpacked, originals from ./fw, output ./packed.
 * The original dump is the base: only files that differ from it are applied, so an
 * unedited folder gives a byte-identical image.
 *
 * Edits that are picked up (later ones win):
 *   regions/*.bin                      same size only
 *   edid/*.bin                         same size only, checksums are fixed
 *   main_app/main_app.bin, main_app/edid/*.bin
 *   resources/<id>/data.bin, NNN_WxH.png, glyphs.png, texts.json
 * Dumps with two firmware images have main_app and resources in bank_a/ and bank_b/. A bank
 * whose resources were overwritten by an update only takes main_app edits; if resources of
 * the other bank move, its resource table is updated to match.
 * Ignored: strings.txt, *.raw and the other JSON files (they are reports).
 */
const fs = require('fs');
const path = require('path');
const zlib = require('zlib');
const crypto = require('crypto');
const { inflateAt, findBanks, APP_HDR, RES_MAGIC, hex } = require('./unpack.js');

// Image header at APP_HDR, u32le: +0 start, +8 RAM end, +c end, +14 CRC32, +20 image end
const FREE_END = 0xfd0000;     // panel data starts here, never grow into it
const fail = (m) => { throw new Error(m); };
const align = (n, a) => Math.ceil(n / a) * a;

// ---------------------------------------------------------------- checksums
const T32 = new Uint32Array(256), T16 = new Uint16Array(256);
for (let i = 0; i < 256; i++) {
  let a = (i << 24) >>> 0, b = i << 8;
  for (let k = 0; k < 8; k++) {
    a = ((a << 1) ^ (a >>> 31 ? 0x04c11db7 : 0)) >>> 0;
    b = ((b << 1) ^ (b & 0x8000 ? 0x8005 : 0)) & 0xffff;
  }
  T32[i] = a; T16[i] = b;
}
const crc32 = (b, c = 0) => { for (const v of b) c = ((c << 8) ^ T32[(c >>> 24) ^ v]) >>> 0; return c; };
const crc16 = (b) => { let c = 0; for (const v of b) c = ((c << 8) & 0xffff) ^ T16[(c >> 8) ^ v]; return c; };

function deflate(data) {
  let best = null;
  for (const memLevel of [8, 9]) for (const strategy of [0, 1]) {
    const r = zlib.deflateRawSync(data, { level: 9, memLevel, strategy, windowBits: 15 });
    if (!best || r.length < best.length) best = r;
  }
  return best;
}

// --------------------------------------------------------------- PNG reader
function readPng(file) {
  const b = fs.readFileSync(file);
  if (b.length < 33 || b.toString('hex', 0, 8) !== '89504e470d0a1a0a') fail(`${file}: not a PNG`);
  const w = b.readUInt32BE(16), h = b.readUInt32BE(20), [depth, type, , , lace] = b.subarray(24, 29);
  const ch = { 0: 1, 2: 3, 3: 1, 4: 2, 6: 4 }[type];
  if (depth !== 8 || !ch || lace) fail(`${file}: save it as a non-interlaced PNG with 8 bits per channel`);
  const idat = [];
  let pal = null, trns = null;
  for (let p = 8; p + 12 <= b.length;) {
    const n = b.readUInt32BE(p), t = b.toString('latin1', p + 4, p + 8), d = b.subarray(p + 8, p + 8 + n);
    if (t === 'IDAT') idat.push(d); else if (t === 'PLTE') pal = d; else if (t === 'tRNS') trns = d;
    p += 12 + n;
  }
  const raw = zlib.inflateSync(Buffer.concat(idat)), stride = w * ch, px = Buffer.alloc(stride * h);
  if (raw.length < (stride + 1) * h) fail(`${file}: truncated PNG`);
  for (let y = 0; y < h; y++) {
    const f = raw[y * (stride + 1)];
    if (f > 4) fail(`${file}: bad PNG filter`);
    for (let x = 0; x < stride; x++) {
      const o = y * stride + x;
      const A = x >= ch ? px[o - ch] : 0, B = y ? px[o - stride] : 0, C = x >= ch && y ? px[o - stride - ch] : 0;
      let add = 0;
      if (f === 1) add = A; else if (f === 2) add = B; else if (f === 3) add = (A + B) >> 1;
      else if (f === 4) {
        const q = A + B - C, a = Math.abs(q - A), bb = Math.abs(q - B), c = Math.abs(q - C);
        add = a <= bb && a <= c ? A : bb <= c ? B : C;
      }
      px[o] = raw[y * (stride + 1) + 1 + x] + add;
    }
  }
  const out = Buffer.alloc(w * h * 4);
  for (let i = 0; i < w * h; i++) {
    const s = i * ch, d = i * 4;
    let r, g, bl, a = 255;
    if (type === 3) {
      const k = px[s];
      if (!pal || k * 3 + 2 >= pal.length) fail(`${file}: bad palette`);
      [r, g, bl] = pal.subarray(k * 3, k * 3 + 3);
      if (trns && k < trns.length) a = trns[k];
    } else if (ch <= 2) {
      r = g = bl = px[s];
      if (ch === 2) a = px[s + 1]; else if (trns && trns.readUInt16BE(0) === r) a = 0;
    } else {
      [r, g, bl] = px.subarray(s, s + 3);
      if (ch === 4) a = px[s + 3];
      else if (trns && trns.readUInt16BE(0) === r && trns.readUInt16BE(2) === g && trns.readUInt16BE(4) === bl) a = 0;
    }
    out[d] = r; out[d + 1] = g; out[d + 2] = bl; out[d + 3] = a;
  }
  return { w, h, px: out };
}

// ------------------------------------------------------------- small editors
// Applies same-size files called <name>_<offset>.bin or <start>-<end>*.bin.
function applyBlobs(target, original, dir, re, log, fix) {
  if (!fs.existsSync(dir)) return;
  for (const f of fs.readdirSync(dir).sort()) {
    const m = re.exec(f);
    if (!m) continue;
    const off = parseInt(m[1], 16);
    let d = fs.readFileSync(path.join(dir, f));
    const size = m[2] ? parseInt(m[2], 16) - off : 128 * (1 + original[off + 126]);
    if (d.length !== size || off + size > original.length) fail(`${path.join(dir, f)}: must stay ${size} bytes, is ${d.length}`);
    if (d.equals(original.subarray(off, off + size))) continue;
    if (fix) d = fix(d);
    d.copy(target, off);
    log(`${path.basename(dir)}/${f}`);
  }
}

function fixEdid(src) {
  const d = Buffer.from(src);
  const sum = (a, b) => (256 - (d.subarray(a, b).reduce((x, y) => x + y, 0) & 255)) & 255;
  for (let o = 0; o < d.length; o += 128) {
    if (o && d[o] === 0x70 && d[o + 2] <= 121) { // DisplayID section has its own checksum
      const c = o + 5 + d[o + 2];
      d[c] = sum(o + 1, c);
    }
    d[o + 127] = sum(o, o + 127);
  }
  return d;
}

function editImages(cur, orig, dir, log) {
  const data = orig.readUInt32BE(4), n = orig.readUInt16BE(64);
  for (let i = 0, p = data; i < n; i++) {
    const w = orig.readUInt16BE(66 + i * 4), h = orig.readUInt16BE(68 + i * 4);
    const bpp = orig[66 + n * 4 + i] === 1 ? 2 : 4, size = w * h * bpp;
    const file = path.join(dir, `${String(i).padStart(3, '0')}_${w}x${h}.png`);
    if (fs.existsSync(file)) {
      const img = readPng(file), out = Buffer.alloc(size);
      if (img.w !== w || img.h !== h) fail(`${file}: must stay ${w}x${h}, is ${img.w}x${img.h}`);
      for (let k = 0; k < w * h; k++) {
        const [r, g, b, a] = img.px.subarray(k * 4, k * 4 + 4);
        if (bpp === 4) out.set([b, g, r, a], k * 4);
        else out.writeUInt16LE(Math.round(r * 31 / 255) << 11 | Math.round(g * 63 / 255) << 5 | Math.round(b * 31 / 255), k * 2);
      }
      if (!out.equals(orig.subarray(p, p + size))) { out.copy(cur, p); log(path.basename(file)); }
    }
    p += align(size, 8);
  }
  return cur;
}

function editFont(cur, orig, dir, log) {
  const file = path.join(dir, 'glyphs.png');
  if (!fs.existsSync(file)) return cur;
  const u = (i) => orig.readUInt32LE(i * 4), count = u(2), w = u(3), metrics = u(7), bits = u(11), size = u(12);
  const g4 = (g) => orig.subarray(metrics + g * 4, metrics + g * 4 + 4);
  let h = 0;
  for (let g = 0; g < count; g++) h = Math.max(h, g4(g)[2] + g4(g)[3]);
  const cols = 32, W = cols * (w + 1), H = Math.ceil(count / cols) * (h + 1), img = readPng(file);
  if (img.w !== W || img.h !== H) fail(`${file}: must stay ${W}x${H}, is ${img.w}x${img.h}`);
  const out = Buffer.alloc(size);
  for (let g = 0, p = 0; g < count; g++) {
    const [, , top, rows] = g4(g), gx = (g % cols) * (w + 1), gy = Math.floor(g / cols) * (h + 1) + top;
    for (let y = 0; y < rows; y++) for (let x = 0; x < w; x++) {
      const o = ((gy + y) * W + gx + x) * 4;
      const v = Math.round((img.px[o] + img.px[o + 1] + img.px[o + 2]) / 3 / 17);
      out[p + y * w / 2 + (x >> 1)] |= x & 1 ? v : v << 4;
    }
    p += rows * w / 2;
  }
  if (!out.equals(orig.subarray(bits, bits + size))) { out.copy(cur, bits); log('glyphs.png'); }
  return cur;
}

function editTexts(cur, orig, dir, log) {
  const file = path.join(dir, 'texts.json');
  if (!fs.existsSync(file)) return cur;
  const langs = JSON.parse(fs.readFileSync(file, 'utf8')), data = orig.readUInt32BE(4);
  if (!Array.isArray(langs) || langs.length !== orig.readUInt32BE(64)) fail(`${file}: number of languages must not change`);
  const head = Buffer.from(orig.subarray(0, data)), pool = [];
  let pos = 0;
  langs.forEach((list, l) => {
    const t = orig.readUInt32BE(68 + l * 4);
    if (list.length !== orig.readUInt32BE(t)) fail(`${file}: number of texts must not change`);
    list.forEach((s, i) => {
      head.writeUInt32BE(pos, t + 4 + i * 4);
      const b = Buffer.from(s + '\0', 'utf16le');
      pool.push(b);
      pos += b.length;
    });
    head.writeUInt32BE(pos, t + 4 + list.length * 4);
  });
  head.writeUInt32BE(pos, 8);
  head.writeUInt32BE(pos, 0x12);
  const out = Buffer.concat([head, ...pool]);
  if (out.equals(orig)) return cur;
  log('texts.json');
  return out;
}

// ------------------------------------------------------------------- scaler
function readTable(buf) {
  const list = [], table = buf.indexOf(RES_MAGIC);
  if (table < 0) fail('resource table not found');
  for (let p = table + 25; ; p += 11) {
    const off = buf.readUInt32BE(p + 2), size = buf.readUInt32BE(p + 6);
    if (!off || !size || off + size > buf.length) break;
    list.push({ p, off, size, name: `${hex(buf.readUInt16BE(p), 4)}_${hex(off)}` });
  }
  return list;
}

function findApp(buf, app) { // the packed app follows an uncompressed loader stub
  for (let o = align(app.start, 16); o < app.end; o += 16) {
    if (buf.readUInt32LE(o) === 0) continue;
    const r = inflateAt(buf, o, app.end);
    if (r && r.data.length > 0x10000) return { off: o, ...r };
  }
  return fail('main application not found');
}
const appHeader = (b) => ({
  start: b.readUInt32LE(APP_HDR), end: b.readUInt32LE(APP_HDR + 0xc),
  crc: b.readUInt32LE(APP_HDR + 0x14), imageEnd: b.readUInt32LE(APP_HDR + 0x20),
});

// The image CRC covers the boot code at the start of the flash, which the banks share, and the
// image itself. The page at 0x10000 is a bank status written later and counts as zeros.
const BOOT_END = 0x10000;
const imageCrc = (buf, boot, end) =>
  crc32(buf.subarray(APP_HDR, end), crc32(Buffer.alloc(APP_HDR - BOOT_END), crc32(boot.subarray(0, BOOT_END))));

// buf starts at the bank, boot at the flash.
function verifyScaler(buf, boot, partial, expect = new Map()) {
  const h = appHeader(buf);
  if (crc32(buf.subarray(h.start, h.end)) !== h.crc) fail('application CRC32 is wrong');
  if (expect.has('app') && buf.readUInt32LE(h.end - 6) !== expect.get('app').length) fail('unpacked size is not where the boot loader reads it');
  if (expect.has('app') && !findApp(buf, h).data.equals(expect.get('app'))) fail('application does not unpack to the edited data');
  if (partial) return;
  if (imageCrc(buf, boot, h.imageEnd) !== buf.readUInt32BE(h.imageEnd)) fail('image CRC32 is wrong');
  const list = readTable(buf);
  list.forEach((e, i) => {
    if (crc16(buf.subarray(e.off, e.off + e.size)) !== 0) fail(`resource ${e.name}: CRC16 is wrong`);
    if (i && e.off < list[i - 1].off + list[i - 1].size) fail(`resource ${e.name}: overlaps the previous one`);
    if (expect.has(i)) {
      const r = inflateAt(buf, e.off, e.off + e.size);
      if (!r || !r.data.equals(expect.get(i))) fail(`resource ${e.name}: does not unpack to the edited data`);
    }
  });
  const last = list[list.length - 1];
  if (last.off + last.size !== h.imageEnd) fail('image end does not match the resource table');
}

function packScaler(flash, origFlash, dir, log) {
  const banks = findBanks(origFlash);
  if (!banks.some((b) => !b.partial)) fail('no bank has a complete image');
  // Make sure the layout is what we think it is before anything is changed.
  for (const b of banks) verifyScaler(origFlash.subarray(b.base), origFlash, b.partial);

  const run = (b) => {
    if (b.name) console.log(`  ${b.name}${b.partial ? ' (application only)' : ''}:`);
    const next = banks.find((o) => o.base > b.base);
    const freeEnd = Math.min(next ? next.base + BOOT_END : FREE_END, FREE_END) - b.base;
    packBank(flash.subarray(b.base), origFlash.subarray(b.base), flash, path.join(dir, b.name), b.partial, freeEnd,
      (f) => log(b.name ? `${b.name}/${f}` : f));
  };
  const full = banks.filter((b) => !b.partial);
  full.forEach(run);
  for (const b of banks.filter((x) => x.partial)) {
    // This bank has no resources of its own. Follow the bank its table was identical to.
    const tableOf = (buf, x) => {
      const list = readTable(origFlash.subarray(x.base));
      return buf.subarray(x.base + x.table, x.base + list[list.length - 1].p + 11);
    };
    const source = full.find((x) => tableOf(origFlash, x).equals(tableOf(origFlash, b)));
    if (!source) console.log(`  ! ${b.name}: resource table matches no other bank, left as is`);
    else if (!tableOf(flash, source).equals(tableOf(origFlash, source))) {
      tableOf(flash, source).copy(tableOf(flash, b));
      console.log(`  ${b.name}: resource table updated to match ${source.name}`);
    }
    run(b);
  }
}

function packBank(buf, orig, boot, dir, partial, freeEnd, log) {
  const expect = new Map(), h = appHeader(orig);

  // --- main application
  const app = findApp(orig, h), appDir = path.join(dir, 'main_app'), appFile = path.join(appDir, 'main_app.bin');
  let data = Buffer.from(app.data);
  if (fs.existsSync(appFile)) {
    const f = fs.readFileSync(appFile);
    if (!f.equals(app.data)) {
      data = f;
      log('main_app/main_app.bin');
      if (f.length !== app.data.length) console.log(`  ! application size changed ${app.data.length} -> ${f.length}, it may not fit in RAM`);
    }
  }
  if (data.length === app.data.length) applyBlobs(data, app.data, path.join(appDir, 'edid'), /^edid_([0-9a-f]+)\.bin$/i, log, fixEdid);
  if (!data.equals(app.data)) {
    // The boot loader reads the unpacked size at exactly end - 6. A wrong value there stops the monitor from starting.
    const packed = deflate(data), end = align(app.off + packed.length + 6, 4);
    // The area up to the next used byte is free to grow into.
    let limit = h.end;
    while (limit < orig.length && (orig[limit] === 0 || orig[limit] === 0xff)) limit++;
    limit &= ~0xffff;
    if (end > Math.max(limit, h.end)) fail(`application is ${end - limit} bytes too big when packed`);
    const oldSize = h.end - h.start, size = end - h.start;
    const sizeAt = buf.subarray(h.start, app.off).indexOf(Buffer.from(Uint32Array.of(oldSize).buffer));
    if (sizeAt < 0) fail('size field of the application stub not found');
    buf.fill(0, app.off, Math.max(end, h.end));
    packed.copy(buf, app.off);
    buf.writeUInt32LE(data.length, end - 6);
    buf.writeUInt32LE(size, h.start + sizeAt);
    buf.writeUInt32LE(orig.readUInt32LE(APP_HDR + 8) - oldSize + size, APP_HDR + 8);
    buf.writeUInt32LE(end, APP_HDR + 0xc);
    expect.set('app', data);
    console.log(`  application: ${app.end - app.off} -> ${packed.length} bytes packed`);
  }

  // --- resources
  const list = partial ? [] : readTable(orig);
  const slots = list.map((e, i) => {
    const same = { data: Buffer.from(buf.subarray(e.off, e.off + e.size)) };
    const rdir = path.join(dir, 'resources', e.name), r = inflateAt(orig, e.off, e.off + e.size);
    if (!r || !fs.existsSync(rdir)) return same;
    const rlog = (f) => log(`resources/${e.name}/${f}`), o = r.data, f = path.join(rdir, 'data.bin');
    let cur = Buffer.from(o);
    if (fs.existsSync(f)) {
      const d = fs.readFileSync(f);
      if (!d.equals(o)) { cur = d; rlog('data.bin'); }
    }
    const magic = o.toString('latin1', 0, 4), type = o.readUInt32BE(12);
    const edit = magic === 'tNoF' ? editFont : magic !== 'MST\0' ? null : type === 1 ? editImages : type === 2 ? editTexts : null;
    if (edit) {
      const before = Buffer.from(cur), next = edit(cur, o, rdir, rlog);
      if (!before.equals(o) && !next.equals(before)) {
        if (before.length !== o.length || edit === editTexts) fail(`${rdir}: edit either data.bin or the files made from it, not both`);
      }
      cur = next;
    }
    if (cur.equals(o)) return same;
    // stream, u32le length, "beef", zeros, CRC16; total is a multiple of 8
    const packed = deflate(cur), slot = Buffer.alloc(align(packed.length + 10, 8));
    packed.copy(slot);
    slot.writeUInt32LE(cur.length, packed.length);
    slot.writeUInt16BE(0xbeef, packed.length + 4);
    slot.writeUInt16BE(crc16(slot.subarray(0, -2)), slot.length - 2);
    expect.set(i, cur);
    console.log(`  resource ${e.name}: ${e.size} -> ${slot.length} bytes packed`);
    return { data: slot };
  });
  if ([...expect.keys()].some((k) => k !== 'app')) {
    const start = list[0].off, oldEnd = h.imageEnd;
    let pos = start, moved = 0;
    slots.forEach((s, i) => { // keep offsets unless something before has grown
      s.off = Math.max(pos, list[i].off);
      if (s.off !== list[i].off) moved++;
      pos = s.off + s.data.length;
    });
    if (pos + 4 > freeEnd) fail(`resources are ${pos + 4 - freeEnd} bytes too big`);
    if (!orig.subarray(oldEnd + 4, Math.max(pos + 4, oldEnd + 4)).every((b) => b === 0xff)) fail('no free space after the resources');
    buf.fill(0, start, pos);
    slots.forEach((s, i) => {
      s.data.copy(buf, s.off);
      buf.writeUInt32BE(s.off, list[i].p + 2);
      buf.writeUInt32BE(s.data.length, list[i].p + 6);
    });
    buf.writeUInt32LE(pos, APP_HDR + 0x20);
    if (moved) console.log(`  ${moved} resources moved, image end 0x${hex(oldEnd)} -> 0x${hex(pos)}`);
  }

  // --- checksums, inner one first
  const n = appHeader(buf);
  buf.writeUInt32LE(crc32(buf.subarray(n.start, n.end)), APP_HDR + 0x14);
  if (!partial) buf.writeUInt32BE(imageCrc(buf, boot, n.imageEnd), n.imageEnd);
  verifyScaler(buf, boot, partial, expect);
  console.log(partial ? '  verified: application CRC32, edited data unpacks correctly (this bank has no image CRC)'
    : '  verified: application CRC32, image CRC32, all resource CRC16s, edited data unpacks correctly');
}

// --------------------------------------------------------------------- main
function pack(dir, outDir, baseArg) {
  const info = JSON.parse(fs.readFileSync(path.join(dir, 'info.json'), 'utf8'));
  const base = baseArg || path.join(__dirname, 'fw', info.source);
  if (!fs.existsSync(base)) fail(`original dump ${base} not found, give it with --base`);
  const orig = fs.readFileSync(base);
  if (crypto.createHash('sha256').update(orig).digest('hex') !== info.sha256) fail(`${base} is not the dump that ${dir} was made from`);
  const names = (l) => l.map((b) => b.name).join();
  const banks = info.kind === 'scaler' ? findBanks(orig) : [];
  if (banks.length > 1 && names(banks) !== names(info.banks || [])) fail(`${dir} was made by an older unpack.js, unpack the dump again`);
  console.log(`\n${dir} (base ${base})`);

  const buf = Buffer.from(orig), changes = [];
  const log = (f) => { changes.push(f); console.log('  changed: ' + f); };
  applyBlobs(buf, orig, path.join(dir, 'regions'), /^([0-9a-f]+)-([0-9a-f]+).*\.bin$/i, log);
  applyBlobs(buf, orig, path.join(dir, 'edid'), /^edid_([0-9a-f]+)\.bin$/i, log, fixEdid);
  if (info.kind === 'scaler') packScaler(buf, orig, dir, log);

  const out = path.join(outDir, `${path.parse(info.source).name}_packed.bin`);
  if (fs.existsSync(out) && fs.realpathSync(out) === fs.realpathSync(base)) fail('refusing to overwrite the original dump');
  fs.mkdirSync(outDir, { recursive: true });
  fs.writeFileSync(out, buf);
  let diff = 0;
  for (let i = 0; i < buf.length; i++) if (buf[i] !== orig[i]) diff++;
  console.log(`  ${changes.length} change(s), ${diff ? diff + ' bytes differ from the original' : 'identical to the original'} -> ${out}`);
}

function main() {
  const args = process.argv.slice(2), dirs = [];
  let out = path.join(__dirname, 'packed'), base = null;
  while (args.length) {
    const a = args.shift();
    if (a === '-h' || a === '--help') return console.log('usage: node pack.js [-o outDir] [--base original.bin] [unpackedChipDir ...]');
    if (a === '-o' || a === '--base') {
      if (!args.length) fail(`${a} needs a value`);
      if (a === '-o') out = path.resolve(args.shift()); else base = args.shift();
    } else dirs.push(a);
  }
  if (!dirs.length) {
    const root = path.join(__dirname, 'unpacked');
    for (const d of fs.readdirSync(root)) if (fs.existsSync(path.join(root, d, 'info.json'))) dirs.push(path.join(root, d));
  }
  if (!dirs.length) fail('nothing to pack');
  if (base && dirs.length > 1) fail('--base works with one chip folder at a time');
  for (const d of dirs) pack(d, out, base);
}

try { main(); } catch (e) { console.error('Error: ' + e.message); process.exitCode = 1; }
