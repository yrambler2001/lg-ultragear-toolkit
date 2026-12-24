#!/usr/bin/env node
'use strict';
/*
 * Unpacks SPI flash dumps of MStar MST9U based LG monitors (made for the 27GP95R).
 * No dependencies. Inputs are only read, never modified.
 *
 *   node unpack.js [-o outDir] [dump.bin | directory ...]
 *
 * Defaults: input ./fw, output ./unpacked (both next to this script).
 * Chips are recognised by content, so file names do not matter.
 *
 * Some dumps (27GP950) hold two firmware images, 'bank_a' at 0 and 'bank_b' at 0x7f0000.
 * They get one subfolder per bank. File names in there use offsets relative to the bank.
 */
const fs = require('fs');
const path = require('path');
const zlib = require('zlib');
const crypto = require('crypto');

const hex = (n, w = 6) => n.toString(16).padStart(w, '0');
const RES_MAGIC = Buffer.from('TEL\tX3i\0', 'latin1');
const EDID_MAGIC = Buffer.from('00ffffffffffff00', 'hex');
const warnings = [];
const warn = (m) => { warnings.push(m); console.warn('  ! ' + m); };

function write(file, data) {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, data);
}
const writeJson = (file, o) => write(file, JSON.stringify(o, null, 2) + '\n');

// ---------------------------------------------------------------- PNG writer
function png(width, height, rgba) {
  const stride = width * 4;
  const raw = Buffer.alloc((stride + 1) * height);
  for (let y = 0; y < height; y++) rgba.copy(raw, y * (stride + 1) + 1, y * stride, (y + 1) * stride);
  const chunk = (type, data) => {
    const body = Buffer.concat([Buffer.from(type, 'latin1'), data]);
    const out = Buffer.alloc(body.length + 8);
    out.writeUInt32BE(data.length, 0);
    body.copy(out, 4);
    out.writeUInt32BE(zlib.crc32(body), body.length + 4);
    return out;
  };
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(width, 0);
  ihdr.writeUInt32BE(height, 4);
  ihdr.set([8, 6, 0, 0, 0], 8);
  return Buffer.concat([Buffer.from('89504e470d0a1a0a', 'hex'),
    chunk('IHDR', ihdr), chunk('IDAT', zlib.deflateSync(raw)), chunk('IEND', Buffer.alloc(0))]);
}

// ------------------------------------------------------------------- deflate
// Streams are raw deflate followed by: u32le unpacked length.
function inflateAt(buf, off, end = buf.length) {
  try {
    const r = zlib.inflateRawSync(buf.subarray(off, end), { info: true, maxOutputLength: 64 << 20 });
    const stop = off + r.engine.bytesWritten;
    let at = stop; // up to 3 zero bytes may stand before the size, so that it is where the boot loader reads it
    while (at < stop + 3 && at + 4 < buf.length && buf[at] === 0 && buf.readUInt32LE(at) !== r.buffer.length) at++;
    if (at + 4 > buf.length || buf.readUInt32LE(at) !== r.buffer.length) return null;
    return { data: r.buffer, end: stop };
  } catch { return null; }
}

// ------------------------------------------------------------------- strings
function strings(buf, min = 6) {
  const out = [];
  let s = -1;
  for (let i = 0; i <= buf.length; i++) {
    const c = i < buf.length ? buf[i] : 0;
    if (c >= 0x20 && c < 0x7f) { if (s < 0) s = i; continue; }
    if (s >= 0 && i - s >= min) out.push(`${hex(s)}  ${buf.toString('latin1', s, i)}`);
    s = -1;
  }
  return out.join('\n') + '\n';
}

// ---------------------------------------------------------------------- EDID
function edids(buf, dir) {
  const list = [];
  for (let o = buf.indexOf(EDID_MAGIC); o >= 0; o = buf.indexOf(EDID_MAGIC, o + 1)) {
    if (o + 128 > buf.length) break;
    const sumOk = (b) => b.reduce((a, c) => a + c, 0) % 256 === 0;
    if (!sumOk(buf.subarray(o, o + 128))) continue;
    const size = 128 * (1 + buf[o + 126]);
    if (o + size > buf.length) continue;
    const e = buf.subarray(o, o + size);
    const m = e.readUInt16BE(8);
    const info = {
      offset: '0x' + hex(o), size,
      manufacturer: [10, 5, 0].map((s) => String.fromCharCode(64 + ((m >> s) & 31))).join(''),
      product: '0x' + hex(e.readUInt16LE(10), 4),
      version: `${e[18]}.${e[19]}`,
      checksumsOk: Array.from({ length: size / 128 }, (_, i) => sumOk(e.subarray(i * 128, i * 128 + 128))).every(Boolean),
    };
    for (const d of [54, 72, 90, 108]) {
      if (e.readUInt16LE(d)) {
        const w = e[d + 2] | (e[d + 4] & 0xf0) << 4, h = e[d + 5] | (e[d + 7] & 0xf0) << 4;
        const ht = w + (e[d + 3] | (e[d + 4] & 15) << 8), vt = h + (e[d + 6] | (e[d + 7] & 15) << 8);
        info.preferred ??= `${w}x${h}@${(e.readUInt16LE(d) * 1e4 / (ht * vt)).toFixed(2)}`;
        continue;
      }
      const text = e.toString('latin1', d + 5, d + 18).split('\n')[0].trim();
      if (e[d + 3] === 0xfc) info.name = text;
      if (e[d + 3] === 0xff) info.serial = text;
      if (e[d + 3] === 0xfd) {
        const f = e[d + 4];
        info.verticalHz = [e[d + 5] + ((f & 3) === 3 ? 255 : 0), e[d + 6] + (f & 2 ? 255 : 0)];
      }
    }
    write(path.join(dir, `edid_${hex(o)}.bin`), e);
    list.push(info);
  }
  if (list.length) writeJson(path.join(dir, 'edids.json'), list);
  return list.length;
}

// --------------------------------------------------------------------- fonts
// u32le header: magic, ver, glyphs, cellW, cellH, 1, 1, metrics, charmap, ranges, cellBytes, bitmap, bitmapSize
function font(buf, dir) {
  const u = (i) => buf.readUInt32LE(i * 4);
  const count = u(2), w = u(3), metrics = u(7), cmap = u(8), ranges = u(9), bits = u(11), size = u(12);
  // Metrics are 4 bytes per glyph: x, advance width, y, bitmap height. Rows are cellW wide.
  const glyphs = [];
  let end = bits;
  for (let g = 0; g < count; g++) {
    const [x, width, y, rows] = buf.subarray(metrics + g * 4, metrics + g * 4 + 4);
    glyphs.push({ x, width, y, rows, offset: end });
    end += rows * w / 2;
  }
  if (end !== bits + size || end > buf.length) return warn(`${dir}: unexpected font layout`);
  const h = Math.max(...glyphs.map((g) => g.y + g.rows));

  const chars = {};
  for (let r = 0; r < ranges; r++) {
    const [first, last, glyph] = [0, 2, 4].map((k) => buf.readUInt16LE(cmap + r * 6 + k));
    for (let c = first; c <= last; c++) (chars[glyph + c - first] ??= []).push(c);
  }
  const cols = 32, rows = Math.ceil(count / cols), W = cols * (w + 1), H = rows * (h + 1);
  const img = Buffer.alloc(W * H * 4);
  for (let i = 0; i < W * H; i++) img.set([40, 40, 60, 255], i * 4);
  for (let g = 0; g < count; g++) {
    const gx = (g % cols) * (w + 1), gy = Math.floor(g / cols) * (h + 1);
    const { rows: gh, y: top, offset } = glyphs[g];
    for (let y = 0; y < gh; y++) for (let x = 0; x < w; x++) {
      const b = buf[offset + y * w / 2 + (x >> 1)];
      const v = (x & 1 ? b & 15 : b >> 4) * 17;
      img.set([v, v, v, 255], ((gy + top + y) * W + gx + x) * 4);
    }
  }
  write(path.join(dir, 'glyphs.png'), png(W, H, img));
  writeJson(path.join(dir, 'font.json'), {
    glyphs: count, cell: [w, h], bitsPerPixel: 4, columnsInSheet: cols,
    map: Array.from({ length: count }, (_, g) => ({
      glyph: g,
      x: glyphs[g].x, y: glyphs[g].y, width: glyphs[g].width, height: glyphs[g].rows,
      codepoints: (chars[g] || []).map((c) => 'U+' + hex(c, 4).toUpperCase()),
      text: (chars[g] || []).map((c) => String.fromCharCode(c)).join(''),
    })),
  });
  return `font: ${count} glyphs ${w}x${h}`;
}

// ------------------------------------------------------------ "MST" packages
// u32be: magic, dataOffset, dataSize, type (1 = images, 2 = texts)
function images(buf, dir) {
  const data = buf.readUInt32BE(4), n = buf.readUInt16BE(64);
  if (66 + n * 5 !== data) return warn(`${dir}: unexpected image table`);
  const index = [];
  let p = data;
  for (let i = 0; i < n; i++) {
    const w = buf.readUInt16BE(66 + i * 4), h = buf.readUInt16BE(68 + i * 4), fmt = buf[66 + n * 4 + i];
    const bpp = { 1: 2, 4: 4 }[fmt];
    if (!bpp || p + w * h * bpp > buf.length) return warn(`${dir}: image ${i} has unknown format ${fmt} or is truncated`);
    const rgba = Buffer.alloc(w * h * 4);
    for (let k = 0; k < w * h; k++) {
      if (bpp === 4) { // B G R A
        const o = p + k * 4;
        rgba[k * 4] = buf[o + 2]; rgba[k * 4 + 1] = buf[o + 1]; rgba[k * 4 + 2] = buf[o]; rgba[k * 4 + 3] = buf[o + 3];
      } else { // RGB565 little endian
        const v = buf.readUInt16LE(p + k * 2);
        rgba[k * 4] = Math.round((v >> 11) * 255 / 31);
        rgba[k * 4 + 1] = Math.round(((v >> 5) & 63) * 255 / 63);
        rgba[k * 4 + 2] = Math.round((v & 31) * 255 / 31);
        rgba[k * 4 + 3] = 255;
      }
    }
    const file = `${String(i).padStart(3, '0')}_${w}x${h}.png`;
    write(path.join(dir, file), png(w, h, rgba));
    index.push({ file, width: w, height: h, format: fmt, offset: '0x' + hex(p) });
    p += Math.ceil(w * h * bpp / 8) * 8; // every image is padded to 8 bytes
  }
  if (p !== buf.length) warn(`${dir}: images end at ${p}, expected ${buf.length}`);
  writeJson(path.join(dir, 'images.json'), index);
  return `images: ${n}`;
}

function texts(buf, dir) {
  const data = buf.readUInt32BE(4), langs = buf.readUInt32BE(64), out = [];
  for (let l = 0; l < langs; l++) {
    const t = buf.readUInt32BE(68 + l * 4), n = buf.readUInt32BE(t);
    if (t + 8 + n * 4 > data) return warn(`${dir}: unexpected text table`);
    const at = (i) => data + buf.readUInt32BE(t + 4 + i * 4);
    out.push(Array.from({ length: n }, (_, i) => buf.toString('utf16le', at(i), at(i + 1)).replace(/\0+$/, '')));
  }
  writeJson(path.join(dir, 'texts.json'), out);
  return `texts: ${out.map((x) => x.length).join(' + ')}`;
}

function resource(buf, dir) {
  if (buf.toString('latin1', 0, 4) === 'tNoF') return font(buf, dir);
  if (buf.toString('latin1', 0, 4) === 'MST\0') {
    const type = buf.readUInt32BE(12);
    if (type === 1) return images(buf, dir);
    if (type === 2) return texts(buf, dir);
  }
  return warn(`${dir}: unknown resource type`);
}

// -------------------------------------------------------------------- chips
// Labels are from the 27GP95R dumps and only used when that dump type is recognised.
const LABELS = {
  scaler: [
    [0x000000, 0x010000, 'boot_and_pm51'], [0x011000, 0x01d400, 'code_11000'], [0x021000, 0x02b900, 'code_21000'],
    [0x031000, 0x034000, 'config_and_resource_table'], [0x034800, 0x195b00, 'main_app_packed'],
    [0x1b0000, 0x1d0000, 'secu_r2_hdcp'], [0x1d0000, 0x740000, 'resources_packed'],
    [0xfd0000, 0xfe0000, 'table_fd4000'], [0xff0000, 0xffc000, 'panel_tables'],
    [0xffc000, 0xffe000, 'settings'], [0xffe000, 0xfff000, 'secure_store'], [0xfff000, 0x1000000, 'settings_backup'],
  ],
  video: [
    [0x000000, 0x08f000, 'main_code'], [0x08f000, 0x0b0000, 'secu_r2_hdcp'], [0x0e4000, 0x0e5000, 'secure_store'],
    [0x0fe000, 0x0ff000, 'settings'], [0x10c000, 0x10e000, 'edid_dp'], [0x114000, 0x115000, 'edid_hdmi_a'],
    [0x116000, 0x117000, 'edid_hdmi_b'],
  ],
};

// Firmware images in a scaler dump. All offsets stored in an image are relative to its base.
// A bank is 'partial' when its image CRC is blank: an update wrote only the application and
// the place of its resources holds other data. The other bank has the resources.
const APP_HDR = 0x11000;
function findBanks(buf) {
  const first = buf.indexOf(RES_MAGIC), list = [];
  for (let t = first; t >= 0; t = buf.indexOf(RES_MAGIC, t + 1)) {
    const base = t - first;
    if (base) {
      if (base & 0xffff) continue;
      const [start, end, imageEnd] = [0, 0xc, 0x20].map((o) => buf.readUInt32LE(base + APP_HDR + o));
      if (!(start < end && end < imageEnd && base + imageEnd + 4 <= buf.length)) continue;
    }
    list.push({ base, table: first });
  }
  if (list.length < 2) return list.map((b) => ({ ...b, name: '', partial: false }));
  return list.map((b, i) => ({
    ...b, name: 'bank_' + String.fromCharCode(97 + i),
    partial: buf.readUInt32BE(b.base + buf.readUInt32LE(b.base + APP_HDR + 0x20)) === 0xffffffff,
  }));
}

function labelsFor(buf, kind) {
  const labels = LABELS[kind] || [];
  const banks = kind === 'scaler' ? findBanks(buf) : [];
  if (banks.length < 2) return labels;
  const [IMG, END] = [0x10000, 0x740000]; // everything else is shared by the banks
  return [
    ...labels.filter(([a]) => a < IMG || a >= 0xfd0000),
    ...banks.flatMap(({ base, name, partial }) => {
      const own = labels.filter(([a]) => a >= IMG && a < END);
      const used = partial ? [...own.filter(([a]) => a < 0x1b0000), [0x1b0000, END, 'overwritten_area']] : own;
      return [...used, [IMG, END, 'image']].map(([a, b, l]) => [base + a, base + b, `${name}_${l}`]);
    }),
  ];
}

function regions(buf, dir, kind) {
  const PAGE = 256, GAP = 0x400, list = [];
  const labels = labelsFor(buf, kind);
  const labelAt = (o) => labels.find(([a, b]) => o >= a && o < b)?.[2];
  for (let o = 0; o < buf.length; o += PAGE) {
    const page = buf.subarray(o, o + PAGE), v = page[0];
    if ((v === 0 || v === 0xff) && page.every((b) => b === v)) continue;
    const last = list[list.length - 1], label = labelAt(o);
    if (last && last.label === label && o - last.end <= GAP) last.end = o + page.length;
    else list.push({ start: o, end: o + page.length, label });
  }
  const index = list.map(({ start, end, label }) => {
    const file = `${hex(start)}-${hex(end)}${label ? '_' + label : ''}.bin`;
    write(path.join(dir, file), buf.subarray(start, end));
    return { file, start: '0x' + hex(start), end: '0x' + hex(end), size: end - start };
  });
  writeJson(path.join(dir, 'regions.json'), index);
  return index.length;
}

function unpackScaler(buf, table, dir, partial) {
  // Main application: first stream with a valid length trailer after the table.
  const first = buf.readUInt32BE(table + 27);
  let app = null;
  for (let o = (table + 0x100) & ~15; o < first && !app; o += 16) {
    if (buf.readUInt32LE(o) === 0xffffffff) continue;
    const r = inflateAt(buf, o, first);
    if (r && r.data.length > 0x10000) app = { off: o, ...r };
  }
  if (app) {
    write(path.join(dir, 'main_app', 'main_app.bin'), app.data);
    write(path.join(dir, 'main_app', 'strings.txt'), strings(app.data));
    const n = edids(app.data, path.join(dir, 'main_app', 'edid'));
    console.log(`  main app @0x${hex(app.off)}-0x${hex(app.end)} -> ${app.data.length} bytes, ${n} EDID templates`);
  } else warn('main application not found');

  if (partial) {
    console.log('  resources: overwritten in this bank, use the ones of the other bank');
    return;
  }

  // Table entries start at +25: u16be id, u32be offset, u32be size, u8 flag
  const index = [];
  for (let p = table + 25; p + 11 <= buf.length; p += 11) {
    const id = buf.readUInt16BE(p), off = buf.readUInt32BE(p + 2), size = buf.readUInt32BE(p + 6);
    if (!off || !size || off + size > buf.length) break;
    const name = `${hex(id, 4)}_${hex(off)}`;
    const item = { id: '0x' + hex(id, 4), offset: '0x' + hex(off), packedSize: size };
    index.push(item);
    const r = inflateAt(buf, off, off + size);
    if (!r) {
      write(path.join(dir, 'resources', name + '.raw'), buf.subarray(off, off + size));
      item.content = 'not a packed stream, saved as is';
    } else {
      item.unpackedSize = r.data.length;
      write(path.join(dir, 'resources', name, 'data.bin'), r.data);
      item.content = resource(r.data, path.join(dir, 'resources', name)) || 'raw only';
    }
    console.log(`  resource ${name}: ${item.content}`);
  }
  writeJson(path.join(dir, 'resources', 'resources.json'), index);
}

function unpack(file, outRoot, used) {
  const buf = fs.readFileSync(file);
  const table = buf.indexOf(RES_MAGIC);
  const kind = table >= 0 ? 'scaler' : buf.includes('HDCPHandler_EnableHdcpTxOnHDMI') ? 'video' : 'unknown';
  let name = path.basename(file, path.extname(file)).trim().replace(/[^\w.-]+/g, '_') + '_' + kind;
  while (used.has(name)) name += '_';
  used.add(name);
  const dir = path.join(outRoot, name);
  console.log(`\n${file} (${buf.length} bytes, ${kind}) -> ${dir}`);
  const before = warnings.length;
  if (kind === 'unknown') warn('chip type not recognised, only generic extraction is done');

  console.log(`  ${regions(buf, path.join(dir, 'regions'), kind)} non-empty regions`);
  write(path.join(dir, 'strings.txt'), strings(buf));
  const n = edids(buf, path.join(dir, 'edid'));
  if (n) console.log(`  ${n} EDIDs`);
  const banks = kind === 'scaler' ? findBanks(buf) : [];
  for (const b of banks) {
    if (b.name) console.log(`  ${b.name} @0x${hex(b.base)}${b.partial ? ' (application only)' : ''}`);
    unpackScaler(buf.subarray(b.base), b.table, path.join(dir, b.name), b.partial);
  }
  writeJson(path.join(dir, 'info.json'), {
    source: path.basename(file), size: buf.length, kind,
    sha256: crypto.createHash('sha256').update(buf).digest('hex'),
    ...(banks.length > 1 && { banks: banks.map((b) => ({ name: b.name, base: '0x' + hex(b.base), partial: b.partial })) }),
    warnings: warnings.slice(before),
  });
}

function main() {
  const args = process.argv.slice(2), inputs = [];
  let out = path.join(__dirname, 'unpacked');
  while (args.length) {
    const a = args.shift();
    if (a === '-h' || a === '--help') return console.log('usage: node unpack.js [-o outDir] [dump.bin | directory ...]');
    if (a === '-o') {
      if (!args.length) throw new Error('-o needs a directory');
      out = path.resolve(args.shift());
    } else inputs.push(a);
  }
  if (!zlib.crc32) throw new Error('Node.js 22.2 or newer is required');
  if (!inputs.length) inputs.push(path.join(__dirname, 'fw'));
  const files = inputs.flatMap((i) => fs.statSync(i).isDirectory()
    ? fs.readdirSync(i).filter((f) => /\.bin$/i.test(f)).sort().map((f) => path.join(i, f)) : [i]);
  if (!files.length) throw new Error('no .bin files found');
  const used = new Set();
  for (const f of files) unpack(f, out, used);
  console.log(`\nDone, ${warnings.length} warning(s). Output: ${out}`);
}

module.exports = { inflateAt, findBanks, APP_HDR, RES_MAGIC, hex };
if (require.main === module) {
  try { main(); } catch (e) { console.error('Error: ' + e.message); process.exitCode = 1; }
}
