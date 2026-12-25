'use strict';
/*
 * Applies edited files to a scaler flash and corrects everything that depends on them: sizes, offsets and
 * checksums. The layout is checked before and after.
 */

const fs = require('fs');
const path = require('path');
const zlib = require('zlib');
const { crc16, crc32 } = require('./checksums.js');
const { edidSize, fixChecksums } = require('./edid.js');
const { resourceType } = require('./resources.js');
const scaler = require('./scaler.js');
const { hex, alignUp, fail } = require('./util.js');

const BOOT_END = 0x10000; // the boot code at the start of the flash is shared by the banks
const MONITOR_DATA = 0xfd0000; // data of the panel starts here, never grow into it
const PROGRAM_KEY = 'program';

// a packed resource: stream, u32le unpacked size, "beef", zeros, CRC-16; a multiple of 8 bytes
const RESOURCE_MARK = 0xbeef;
const RESOURCE_TRAILER = 10;
const RESOURCE_ALIGNMENT = 8;
// the packed program is followed by its unpacked size (u32le) and 2 more bytes
const PROGRAM_TRAILER = 6;

function deflateSmallest(data) {
  let best = null;
  for (const memLevel of [8, 9]) {
    for (const strategy of [zlib.constants.Z_DEFAULT_STRATEGY, zlib.constants.Z_FILTERED]) {
      const packed = zlib.deflateRawSync(data, { level: 9, memLevel, strategy, windowBits: 15 });
      if (!best || packed.length < best.length) best = packed;
    }
  }
  return best;
}

/**
 * Applies same-size files called <name>_<offset>.bin or <start>-<end>*.bin.
 * repair: changes a file before it is applied.
 */
function applyBlocks(target, original, folder, pattern, log, repair = (data) => data) {
  if (!fs.existsSync(folder)) return;
  for (const name of fs.readdirSync(folder).sort()) {
    const match = pattern.exec(name);
    if (!match) continue;
    const offset = parseInt(match[1], 16);
    const size = match[2] ? parseInt(match[2], 16) - offset : edidSize(original, offset);
    const data = fs.readFileSync(path.join(folder, name));
    if (data.length !== size || offset + size > original.length) {
      fail(`${path.join(folder, name)}: must stay ${size} bytes, is ${data.length}`);
    }
    if (data.equals(original.subarray(offset, offset + size))) continue;
    repair(data).copy(target, offset);
    log(`${path.basename(folder)}/${name}`);
  }
}

function applyRegions(target, original, folder, log) {
  applyBlocks(target, original, folder, /^([0-9a-f]+)-([0-9a-f]+).*\.bin$/i, log);
}

function applyEdids(target, original, folder, log) {
  applyBlocks(target, original, folder, /^edid_([0-9a-f]+)\.bin$/i, log, fixChecksums);
}

function findProgram(bank) {
  const { start, end } = scaler.readHeader(bank);
  return scaler.findProgram(bank, alignUp(start, 16), end) ?? fail('main application not found');
}

/**
 * CRC of the boot code and the image. The page at 0x10000 is a bank status that is written later, so it
 * counts as zeros.
 */
function imageCrc(bank, flash, imageEnd) {
  let value = crc32(flash.subarray(0, BOOT_END));
  value = crc32(Buffer.alloc(scaler.HEADER - BOOT_END), value);
  return crc32(bank.subarray(scaler.HEADER, imageEnd), value);
}

// ------------------------------------------------------------------------------------- checking

function verifyProgram(bank, header, expected) {
  if (crc32(bank.subarray(header.start, header.end)) !== header.programCrc) {
    fail('application CRC32 is wrong');
  }
  if (!expected) return;
  if (bank.readUInt32LE(header.end - PROGRAM_TRAILER) !== expected.length) {
    fail('unpacked size is not where the boot loader reads it');
  }
  if (!findProgram(bank).data.equals(expected)) {
    fail('application does not unpack to the edited data');
  }
}

function verifyResources(bank, header, expected) {
  let end = 0;
  for (const { name, offset, size } of scaler.readResourceTable(bank)) {
    if (crc16(bank.subarray(offset, offset + size)) !== 0) fail(`resource ${name}: CRC16 is wrong`);
    if (offset < end) fail(`resource ${name}: overlaps the previous one`);
    end = offset + size;
    const data = expected.get(offset);
    if (data && !scaler.inflateAt(bank, offset, end)?.data.equals(data)) {
      fail(`resource ${name}: does not unpack to the edited data`);
    }
  }
  if (end !== header.imageEnd) fail('image end does not match the resource table');
}

/** expected: PROGRAM_KEY or the offset of a resource -> its unpacked data. */
function verifyBank(bank, flash, partial, expected = new Map()) {
  const header = scaler.readHeader(bank);
  verifyProgram(bank, header, expected.get(PROGRAM_KEY));
  if (partial) return;
  if (imageCrc(bank, flash, header.imageEnd) !== bank.readUInt32BE(header.imageEnd)) {
    fail('image CRC32 is wrong');
  }
  verifyResources(bank, header, expected);
}

// -------------------------------------------------------------------------------------- program

/** Returns the edited program, or null if nothing was changed. */
function readEditedProgram(original, folder, log) {
  const file = path.join(folder, 'main_app.bin');
  let data = Buffer.from(original);
  if (fs.existsSync(file)) {
    const edited = fs.readFileSync(file);
    if (!edited.equals(original)) {
      data = edited;
      log('main_app/main_app.bin');
      if (edited.length !== original.length) {
        const sizes = `${original.length} -> ${edited.length}`;
        console.log(`  ! application size changed ${sizes}, it may not fit in RAM`);
      }
    }
  }
  if (data.length === original.length) applyEdids(data, original, path.join(folder, 'edid'), log);
  return data.equals(original) ? null : data;
}

/** The unused area behind the program is free to grow into. */
function programLimit(bank, end) {
  let limit = end;
  while (limit < bank.length && (bank[limit] === 0 || bank[limit] === 0xff)) limit++;
  return Math.max(limit & ~0xffff, end);
}

function writeProgram(bank, original, program, data) {
  const header = scaler.readHeader(original);
  const packed = deflateSmallest(data);
  const end = alignUp(program.offset + packed.length + PROGRAM_TRAILER, 4);
  const limit = programLimit(original, header.end);
  if (end > limit) fail(`application is ${end - limit} bytes too big when packed`);

  // the loader stub holds the packed size, including itself
  const oldSize = header.end - header.start;
  const newSize = end - header.start;
  const stub = bank.subarray(header.start, program.offset);
  const sizeField = Buffer.alloc(4);
  sizeField.writeUInt32LE(oldSize);
  const sizeOffset = stub.indexOf(sizeField);
  if (sizeOffset < 0) fail('size field of the application stub not found');
  stub.writeUInt32LE(newSize, sizeOffset);

  bank.fill(0, program.offset, Math.max(end, header.end));
  packed.copy(bank, program.offset);
  // The boot loader reads the unpacked size exactly here. A wrong value stops the monitor from starting.
  bank.writeUInt32LE(data.length, end - PROGRAM_TRAILER);
  scaler.writeHeaderField(bank, 'ramEnd', header.ramEnd - oldSize + newSize);
  scaler.writeHeaderField(bank, 'end', end);
  console.log(`  application: ${program.end - program.offset} -> ${packed.length} bytes packed`);
}

// ------------------------------------------------------------------------------------ resources

/** Returns the edited data of a resource, or null if nothing was changed. */
function readEditedResource(original, folder, log) {
  let data = Buffer.from(original);
  const file = path.join(folder, 'data.bin');
  if (fs.existsSync(file)) {
    const edited = fs.readFileSync(file);
    if (!edited.equals(original)) {
      data = edited;
      log('data.bin');
    }
  }
  const type = resourceType(original);
  if (type) {
    const before = Buffer.from(data);
    data = type.applyEdits(data, original, folder, log);
    const bothEdited = !before.equals(original) && !data.equals(before);
    if (bothEdited && (before.length !== original.length || type.rebuildsEverything)) {
      fail(`${folder}: edit either data.bin or the files made from it, not both`);
    }
  }
  return data.equals(original) ? null : data;
}

function packResource(data) {
  const stream = deflateSmallest(data);
  const packed = Buffer.alloc(alignUp(stream.length + RESOURCE_TRAILER, RESOURCE_ALIGNMENT));
  stream.copy(packed);
  packed.writeUInt32LE(data.length, stream.length);
  packed.writeUInt16BE(RESOURCE_MARK, stream.length + 4);
  packed.writeUInt16BE(crc16(packed.subarray(0, -2)), packed.length - 2);
  return packed;
}

/** Returns [{ entry, packed, data }]; data only for changed resources. */
function collectResources(bank, original, folder, log) {
  return scaler.readResourceTable(original).map((entry) => {
    const { name, offset, size } = entry;
    const present = Buffer.from(bank.subarray(offset, offset + size));
    const resourceFolder = path.join(folder, name);
    const stream = scaler.inflateAt(original, offset, offset + size);
    if (!stream || !fs.existsSync(resourceFolder)) return { entry, packed: present };
    const logFile = (file) => log(`resources/${name}/${file}`);
    const data = readEditedResource(stream.data, resourceFolder, logFile);
    if (!data) return { entry, packed: present };
    const packed = packResource(data);
    console.log(`  resource ${name}: ${size} -> ${packed.length} bytes packed`);
    return { entry, packed, data };
  });
}

/** Writes all resources. They keep their offsets unless something before them has grown. */
function writeResources(bank, original, resources, freeEnd) {
  const oldEnd = scaler.readHeader(original).imageEnd;
  const start = resources[0].entry.offset;
  let end = start;
  let moved = 0;
  for (const resource of resources) {
    resource.offset = Math.max(end, resource.entry.offset);
    if (resource.offset !== resource.entry.offset) moved++;
    end = resource.offset + resource.packed.length;
  }
  const crcSize = 4;
  if (end + crcSize > freeEnd) fail(`resources are ${end + crcSize - freeEnd} bytes too big`);
  const newlyUsed = original.subarray(oldEnd + crcSize, Math.max(end, oldEnd) + crcSize);
  if (!newlyUsed.every((byte) => byte === 0xff)) fail('no free space after the resources');

  bank.fill(0, start, end);
  for (const { entry, offset, packed } of resources) {
    packed.copy(bank, offset);
    scaler.writeResourceEntry(bank, entry, offset, packed.length);
  }
  scaler.writeHeaderField(bank, 'imageEnd', end);
  if (moved) console.log(`  ${moved} resources moved, image end 0x${hex(oldEnd)} -> 0x${hex(end)}`);
}

// ---------------------------------------------------------------------------------------- banks

function writeChecksums(bank, flash, partial) {
  const { start, end, imageEnd } = scaler.readHeader(bank);
  scaler.writeHeaderField(bank, 'programCrc', crc32(bank.subarray(start, end)));
  if (!partial) bank.writeUInt32BE(imageCrc(bank, flash, imageEnd), imageEnd); // covers the first one
}

function packBank(bank, original, flash, { folder, partial, freeEnd, log }) {
  const expected = new Map();
  const program = findProgram(original);
  const programData = readEditedProgram(program.data, path.join(folder, 'main_app'), log);
  if (programData) {
    writeProgram(bank, original, program, programData);
    expected.set(PROGRAM_KEY, programData);
  }
  if (!partial) {
    const resources = collectResources(bank, original, path.join(folder, 'resources'), log);
    if (resources.some(({ data }) => data)) {
      writeResources(bank, original, resources, freeEnd);
      for (const { offset, data } of resources) if (data) expected.set(offset, data);
    }
  }
  writeChecksums(bank, flash, partial);
  verifyBank(bank, flash, partial, expected);
  console.log(
    partial
      ? '  verified: application CRC32, edited data unpacks correctly (this bank has no image CRC)'
      : '  verified: application CRC32, image CRC32, all resource CRC16s, edited data unpacks correctly',
  );
}

/** The part of a flash that holds the resource table of a bank. */
function resourceTable(flash, original, { base, table }) {
  const last = scaler.readResourceTable(original.subarray(base)).at(-1);
  return flash.subarray(base + table, base + last.entryOffset + scaler.TABLE_ENTRY_SIZE);
}

/** A bank without resources of its own uses those of the bank with the identical table. */
function followMovedResources(flash, original, bank, completeBanks) {
  const oldTable = resourceTable(original, original, bank);
  const source = completeBanks.find((other) => resourceTable(original, original, other).equals(oldTable));
  if (!source) {
    console.log(`  ! ${bank.name}: resource table matches no other bank, left as is`);
    return;
  }
  const newTable = resourceTable(flash, original, source);
  if (newTable.equals(oldTable)) return;
  newTable.copy(resourceTable(flash, original, bank));
  console.log(`  ${bank.name}: resource table updated to match ${source.name}`);
}

/** Applies everything below the folder of an unpacked scaler dump, except regions/ and edid/. */
function packScaler(flash, original, folder, log) {
  const banks = scaler.findBanks(original);
  const complete = banks.filter((bank) => !bank.partial);
  if (!complete.length) fail('no bank has a complete image');
  // make sure that the layout is understood before anything is changed
  for (const { base, partial } of banks) verifyBank(original.subarray(base), original, partial);

  const pack = ({ name, base, partial }) => {
    if (name) console.log(`  ${name}${partial ? ' (application only)' : ''}:`);
    const next = banks.find((other) => other.base > base);
    const freeEnd = Math.min(next ? next.base + BOOT_END : MONITOR_DATA, MONITOR_DATA) - base;
    packBank(flash.subarray(base), original.subarray(base), flash, {
      folder: path.join(folder, name),
      partial,
      freeEnd,
      log: (file) => log(name ? `${name}/${file}` : file),
    });
  };
  complete.forEach(pack);
  for (const bank of banks.filter(({ partial }) => partial)) {
    followMovedResources(flash, original, bank, complete);
    pack(bank);
  }
}

module.exports = { applyRegions, applyEdids, packScaler };
