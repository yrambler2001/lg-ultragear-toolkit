#!/usr/bin/env node
'use strict';
/*
 * Unpacks the flash dumps of the LG 27GP950 and 27GP95R. See "What is in a dump" in README.md.
 * No dependencies. Dumps are only read, never modified.
 */

const crypto = require('crypto');
const fs = require('fs');
const path = require('path');
const zlib = require('zlib');
const { describeEdid, findEdids } = require('./flashlib/edid.js');
const { findRegions } = require('./flashlib/regions.js');
const { resourceType } = require('./flashlib/resources.js');
const scaler = require('./flashlib/scaler.js');
const { hex, fail, writeFile, writeJson, runTool } = require('./flashlib/util.js');

const USAGE = `usage: node unpack.js [-o outDir] [dump.bin | directory ...]

Default: every dump in ./fw, output ./unpacked (both next to this script).
Chips are recognised by content, so file names do not matter.
Dumps of the 27GP950 hold two firmware images; they get one subfolder per bank, and file names in there
use offsets relative to the bank.`;

const VIDEO_CHIP_TEXT = 'HDCPHandler_EnableHdcpTxOnHDMI';
const MIN_TEXT_LENGTH = 6;

const warnings = [];
function warn(message) {
  warnings.push(message);
  console.warn('  ! ' + message);
}

/** Printable texts with their offsets, like the Unix tool "strings". */
function findTexts(data) {
  const lines = [];
  let start = -1;
  for (let at = 0; at <= data.length; at++) {
    const isText = at < data.length && data[at] >= 0x20 && data[at] < 0x7f;
    if (isText) {
      if (start < 0) start = at;
      continue;
    }
    if (start >= 0 && at - start >= MIN_TEXT_LENGTH) {
      lines.push(`${hex(start)}  ${data.toString('latin1', start, at)}`);
    }
    start = -1;
  }
  return lines.join('\n') + '\n';
}

/** Returns how many EDIDs were found. */
function writeEdids(data, folder) {
  const edids = findEdids(data);
  for (const edid of edids) {
    writeFile(path.join(folder, `edid_${hex(edid.offset)}.bin`), edid.data);
  }
  if (edids.length) writeJson(path.join(folder, 'edids.json'), edids.map(describeEdid));
  return edids.length;
}

function writeRegions(flash, folder, kind) {
  const index = findRegions(flash, kind).map(({ start, end, label }) => {
    const file = `${hex(start)}-${hex(end)}${label ? '_' + label : ''}.bin`;
    writeFile(path.join(folder, file), flash.subarray(start, end));
    return { file, start: '0x' + hex(start), end: '0x' + hex(end), size: end - start };
  });
  writeJson(path.join(folder, 'regions.json'), index);
  return index.length;
}

function unpackProgram(bank, table, folder) {
  const [firstResource] = scaler.readResourceTable(bank);
  const from = (table + 0x100) & ~15;
  const program = scaler.findProgram(bank, from, firstResource.offset);
  if (!program) {
    warn('main application not found');
    return;
  }
  const { data, offset, end } = program;
  writeFile(path.join(folder, 'main_app.bin'), data);
  writeFile(path.join(folder, 'strings.txt'), findTexts(data));
  const edidCount = writeEdids(data, path.join(folder, 'edid'));
  const place = `0x${hex(offset)}-0x${hex(end)}`;
  console.log(`  main app @${place} -> ${data.length} bytes, ${edidCount} EDID templates`);
}

/** Returns a description of the content. */
function unpackResource(data, folder) {
  const type = resourceType(data);
  if (!type) {
    warn(`${folder}: unknown resource type`);
    return 'raw only';
  }
  try {
    return type.unpack(data, folder, warn);
  } catch (error) {
    warn(error.message);
    return 'raw only';
  }
}

function unpackResources(bank, folder) {
  const index = scaler.readResourceTable(bank).map(({ id, offset, size, name }) => {
    const item = { id: '0x' + hex(id, 4), offset: '0x' + hex(offset), packedSize: size };
    const stream = scaler.inflateAt(bank, offset, offset + size);
    if (stream) {
      item.unpackedSize = stream.data.length;
      writeFile(path.join(folder, name, 'data.bin'), stream.data);
      item.content = unpackResource(stream.data, path.join(folder, name));
    } else {
      writeFile(path.join(folder, name + '.raw'), bank.subarray(offset, offset + size));
      item.content = 'not a packed stream, saved as is';
    }
    console.log(`  resource ${name}: ${item.content}`);
    return item;
  });
  writeJson(path.join(folder, 'resources.json'), index);
}

function unpackBank(flash, { name, base, table, partial }, folder) {
  if (name) console.log(`  ${name} @0x${hex(base)}${partial ? ' (application only)' : ''}`);
  const bank = flash.subarray(base);
  const bankFolder = path.join(folder, name);
  unpackProgram(bank, table, path.join(bankFolder, 'main_app'));
  if (partial) {
    console.log('  resources: overwritten in this bank, use the ones of the other bank');
  } else {
    unpackResources(bank, path.join(bankFolder, 'resources'));
  }
}

function folderName(file, kind, usedNames) {
  const stem = path.basename(file, path.extname(file)).trim();
  let name = `${stem.replace(/[^\w.-]+/g, '_')}_${kind}`;
  while (usedNames.has(name)) name += '_';
  usedNames.add(name);
  return name;
}

function unpackDump(file, outputFolder, usedNames) {
  const flash = fs.readFileSync(file);
  const banks = scaler.findBanks(flash);
  const kind = banks.length ? 'scaler' : flash.includes(VIDEO_CHIP_TEXT) ? 'video' : 'unknown';
  const folder = path.join(outputFolder, folderName(file, kind, usedNames));
  console.log(`\n${file} (${flash.length} bytes, ${kind}) -> ${folder}`);
  const earlierWarnings = warnings.length;
  if (kind === 'unknown') warn('chip type not recognised, only generic extraction is done');

  console.log(`  ${writeRegions(flash, path.join(folder, 'regions'), kind)} non-empty regions`);
  writeFile(path.join(folder, 'strings.txt'), findTexts(flash));
  const edidCount = writeEdids(flash, path.join(folder, 'edid'));
  if (edidCount) console.log(`  ${edidCount} EDIDs`);
  for (const bank of banks) unpackBank(flash, bank, folder);

  const info = {
    source: path.basename(file),
    size: flash.length,
    kind,
    sha256: crypto.createHash('sha256').update(flash).digest('hex'),
  };
  if (banks.length > 1) {
    info.banks = banks.map(({ name, base, partial }) => ({ name, base: '0x' + hex(base), partial }));
  }
  info.warnings = warnings.slice(earlierWarnings);
  writeJson(path.join(folder, 'info.json'), info);
}

function dumpsIn(input) {
  if (!fs.statSync(input).isDirectory()) return [input];
  const names = fs.readdirSync(input).filter((name) => /\.bin$/i.test(name));
  return names.sort().map((name) => path.join(input, name));
}

function main(args) {
  const inputs = [];
  let output = path.join(__dirname, 'unpacked');
  while (args.length) {
    const argument = args.shift();
    if (argument === '-h' || argument === '--help') {
      console.log(USAGE);
      return;
    }
    if (argument === '-o') {
      if (!args.length) fail('-o needs a directory');
      output = path.resolve(args.shift());
    } else {
      inputs.push(argument);
    }
  }
  if (!zlib.crc32) fail('Node.js 22.2 or newer is required');
  if (!inputs.length) inputs.push(path.join(__dirname, 'fw'));
  const files = inputs.flatMap(dumpsIn);
  if (!files.length) fail('no .bin files found');
  const usedNames = new Set();
  for (const file of files) unpackDump(file, output, usedNames);
  console.log(`\nDone, ${warnings.length} warning(s). Output: ${output}`);
}

runTool(main);
