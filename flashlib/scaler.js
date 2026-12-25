'use strict';
/*
 * Layout of the scaler's flash (chip 1).
 *
 * The 27GP950 holds two firmware images, "bank_a" at 0 and "bank_b" at 0x7f0000; the 27GP95R holds one.
 * All offsets stored in an image are relative to its base.
 */

const zlib = require('zlib');
const { hex, fail } = require('./util.js');

const RESOURCE_MAGIC = Buffer.from('TEL\tX3i\0', 'latin1');
const TABLE_FIRST_ENTRY = 25;
const TABLE_ENTRY_SIZE = 11;

const HEADER = 0x11000;
const HEADER_FIELDS = {
  start: 0x00, // of the program: an uncompressed loader stub, then the packed program
  ramStart: 0x04,
  ramEnd: 0x08,
  end: 0x0c,
  programCrc: 0x14,
  imageEnd: 0x20, // followed by the CRC of the whole image, big endian
};

const MAX_UNPACKED_SIZE = 64 << 20;
const MIN_PROGRAM_SIZE = 0x10000;

function readHeader(bank) {
  return Object.fromEntries(
    Object.entries(HEADER_FIELDS).map(([name, offset]) => [name, bank.readUInt32LE(HEADER + offset)]),
  );
}

function writeHeaderField(bank, name, value) {
  bank.writeUInt32LE(value, HEADER + HEADER_FIELDS[name]);
}

/**
 * Unpacks a raw deflate stream that is followed by its unpacked size (u32le).
 * Returns { data, end }, or null if there is no such stream at this offset.
 */
function inflateAt(buffer, offset, limit = buffer.length) {
  let result;
  try {
    const options = { info: true, maxOutputLength: MAX_UNPACKED_SIZE };
    result = zlib.inflateRawSync(buffer.subarray(offset, limit), options);
  } catch {
    return null;
  }
  const data = result.buffer;
  const end = offset + result.engine.bytesWritten;
  const isSize = (at) => at + 4 <= buffer.length && buffer.readUInt32LE(at) === data.length;
  // up to 3 zero bytes may stand before the size, so that it is where the boot loader reads it
  let at = end;
  while (at < end + 3 && at + 4 < buffer.length && buffer[at] === 0 && !isSize(at)) at++;
  return isSize(at) ? { data, end } : null;
}

/** The main program: the first big stream in this range. Returns { offset, data, end } or null. */
function findProgram(bank, from, limit) {
  for (let offset = from; offset < limit; offset += 16) {
    const first = bank.readUInt32LE(offset);
    if (first === 0 || first === 0xffffffff) continue;
    const stream = inflateAt(bank, offset, limit);
    if (stream && stream.data.length > MIN_PROGRAM_SIZE) return { offset, ...stream };
  }
  return null;
}

/** Entries: u16be id, u32be offset, u32be size, u8 flag. entryOffset is where the entry itself is. */
function readResourceTable(bank) {
  const table = bank.indexOf(RESOURCE_MAGIC);
  if (table < 0) fail('resource table not found');
  const entries = [];
  let entryOffset = table + TABLE_FIRST_ENTRY;
  for (; entryOffset + TABLE_ENTRY_SIZE <= bank.length; entryOffset += TABLE_ENTRY_SIZE) {
    const id = bank.readUInt16BE(entryOffset);
    const offset = bank.readUInt32BE(entryOffset + 2);
    const size = bank.readUInt32BE(entryOffset + 6);
    if (!offset || !size || offset + size > bank.length) break;
    entries.push({ entryOffset, id, offset, size, name: `${hex(id, 4)}_${hex(offset)}` });
  }
  return entries;
}

function writeResourceEntry(bank, entry, offset, size) {
  bank.writeUInt32BE(offset, entry.entryOffset + 2);
  bank.writeUInt32BE(size, entry.entryOffset + 6);
}

function isImageAt(flash, base) {
  const { start, end, imageEnd } = readHeader(flash.subarray(base));
  return start < end && end < imageEnd && base + imageEnd + 4 <= flash.length;
}

/**
 * The firmware images in a flash: [{ name, base, table, partial }]; the name is empty if there is only one.
 *
 * A bank is "partial" when its image CRC is blank: an update wrote only the program, and the place of its
 * resources holds other data. The other bank has the resources.
 */
function findBanks(flash) {
  const table = flash.indexOf(RESOURCE_MAGIC);
  const bases = [];
  for (let at = table; at >= 0; at = flash.indexOf(RESOURCE_MAGIC, at + 1)) {
    const base = at - table;
    if (base === 0 || (base % 0x10000 === 0 && isImageAt(flash, base))) bases.push(base);
  }
  if (bases.length < 2) return bases.map((base) => ({ base, table, name: '', partial: false }));
  return bases.map((base, index) => {
    const { imageEnd } = readHeader(flash.subarray(base));
    return {
      base,
      table,
      name: 'bank_' + String.fromCharCode('a'.charCodeAt(0) + index),
      partial: flash.readUInt32BE(base + imageEnd) === 0xffffffff,
    };
  });
}

module.exports = {
  HEADER,
  TABLE_ENTRY_SIZE,
  readHeader,
  writeHeaderField,
  inflateAt,
  findProgram,
  readResourceTable,
  writeResourceEntry,
  findBanks,
};
