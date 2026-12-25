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
const { findBanks, findProgram, readHeader } = require('../flashlib/scaler.js');
const { fail, writeFile, runTool } = require('../flashlib/util.js');

const AEON = 'AEON:LE:32:R2';
const I8051 = '8051:BE:16:default';
const VIDEO_CHIP_TEXT = 'HDCPHandler_EnableHdcpTxOnHDMI';

const RESET_OFFSET = 0x100;
const RESET_CODE = 0x506001c0; // the first instruction of every AEON program, at RESET_OFFSET
const LJMP_8051 = 0x02;

const RAM_END = 0x1000000;
const STUB_SIZE = 0x3800; // the packed program starts behind the loader stub
const STAGE2_ADDRESS = 0x1000100;
const HDCP_ADDRESS = 0xa00000;
const HDCP_RAM_SIZE = 0x100000;
const SRAM_ADDRESS = 0xb0000000;
const SRAM_SIZE = 0x40000;
const HIGH_LOAD_ADDRESS = 0xffc00000;

const hex = (number) => '0x' + number.toString(16);
const block = (name, start, size, flags = '') => `block:${name}:${hex(start)}:${hex(size)}:${flags}`;
const entry = (address, name = 'reset') => `entry:${hex(address)}:${name}`;
const MMIO = block('mmio', 0xa0000000, 0x400000, 'v');
const SRAM = block('sram', SRAM_ADDRESS, SRAM_SIZE);

const startsWithReset = (data, offset) => data.readUInt32BE(offset + RESET_OFFSET) === RESET_CODE;

/** The range without the unused bytes at its end. */
function trimmed(data, from, to) {
  let end = to;
  while (end > from && (data[end - 1] === 0 || data[end - 1] === 0xff)) end--;
  return data.subarray(from, end);
}

/** Constants that are built by b.movhi and b.addi or b.ori: [{ at, register, value }] */
function findConstants(code) {
  const MOVHI = 0x30;
  const ADDI = 0x3f;
  const ORI = 0x32;
  const MAX_DISTANCE = 24;
  const constants = [];
  for (let at = 0; at + 8 <= code.length; at++) {
    if (code[at] >> 2 !== MOVHI || (code[at + 3] & 31) !== 1) continue;
    const word = code.readUInt32BE(at);
    const register = (word >>> 21) & 31;
    const upper = (word >>> 5) & 0xffff;
    for (let next = at + 4; next + 4 <= code.length && next < at + MAX_DISTANCE; next++) {
      const opcode = code[next] >> 2;
      const source = code.readUInt16BE(next) & 31;
      if ((opcode !== ADDI && opcode !== ORI) || source !== register) continue;
      const lower = opcode === ADDI ? code.readInt16BE(next + 2) : code.readUInt16BE(next + 2);
      constants.push({ at, register, value: (upper * 0x10000 + lower) >>> 0 });
      break;
    }
  }
  return constants;
}

// ------------------------------------------------------------------------------ chip 1: scaler

/** Stage 1 calls copy(r3 = address in DRAM, r4 = address in the flash, r5 = size). */
function findStage2(stage1) {
  const constants = findConstants(stage1);
  const index = constants.findIndex((target, i) => {
    const [source, size] = constants.slice(i + 1, i + 3);
    return (
      target.register === 3 &&
      target.value === STAGE2_ADDRESS &&
      source?.register === 4 &&
      size?.register === 5 &&
      size.at - target.at < 32
    );
  });
  if (index < 0) return null;
  return { offset: constants[index + 1].value, size: constants[index + 2].value };
}

/** The boot chain is shared by the banks. */
function bootParts(flash, file) {
  const parts = [
    { name: 'pm_boot_8051', language: I8051, base: 0, data: trimmed(flash, 0, 0x100), setup: [entry(0)] },
  ];
  if (!startsWithReset(flash, 0)) return parts;
  const stage1 = flash.subarray(0, 0x2000 + trimmed(flash, 0x2000, 0x7100).length);
  parts.push({
    name: 'boot_stage1',
    language: AEON,
    base: 0,
    data: stage1,
    setup: [entry(RESET_OFFSET), MMIO, SRAM],
  });
  const stage2 = findStage2(stage1);
  if (!stage2) {
    console.warn('warning: boot stage 2 not found');
    return parts;
  }
  parts.push({
    name: 'boot_stage2',
    language: AEON,
    base: STAGE2_ADDRESS,
    data: flash.subarray(stage2.offset, stage2.offset + stage2.size),
    setup: [
      entry(STAGE2_ADDRESS, 'entry'),
      MMIO,
      SRAM,
      `file:flash:0x0:${hex(stage1.length)}:${path.resolve(file)}`,
    ],
  });
  return parts;
}

/** The loader copies the uncompressed stub to the RAM base and inflates the program behind it. */
function mainPart(bank, prefix) {
  const { start, ramStart, end } = readHeader(bank);
  const program = findProgram(bank, start + STUB_SIZE, end);
  if (!program) fail(`${prefix}main program not found`);
  const data = Buffer.concat([bank.subarray(start, program.offset), program.data]);
  const top = ramStart + data.length;
  return {
    name: prefix + 'main',
    language: AEON,
    base: ramStart,
    data,
    setup: [entry(ramStart + RESET_OFFSET), block('bss', top, RAM_END - top), MMIO, SRAM],
  };
}

/** An 8-byte header, then an image. A bank hit by an update has other data here. */
function hdcpPart(flash, base, prefix) {
  const start = base + 0x1b0008;
  if (!startsWithReset(flash, start)) return null;
  const data = trimmed(flash, start, base + 0x1c8000);
  const freeRam = block('ram', HDCP_ADDRESS + data.length, HDCP_RAM_SIZE - data.length);
  return {
    name: prefix + 'secu_r2',
    language: AEON,
    base: HDCP_ADDRESS,
    data,
    setup: [entry(HDCP_ADDRESS + RESET_OFFSET), freeRam, MMIO, SRAM],
  };
}

function bankParts(flash, { name, base }) {
  const prefix = name ? name + '_' : '';
  const parts = [];
  for (const [part, start, end] of [
    ['pm51', 0x11080, 0x20000],
    ['mcu2_8051', 0x21080, 0x31000],
  ]) {
    if (flash[base + start] !== LJMP_8051) continue;
    parts.push({
      name: prefix + part,
      language: I8051,
      base: 0,
      data: trimmed(flash, base + start, base + end),
      setup: ['vectors8051'],
    });
  }
  parts.push(mainPart(flash.subarray(base), prefix));
  const hdcp = hdcpPart(flash, base, prefix);
  if (hdcp) parts.push(hdcp);
  return parts;
}

// ------------------------------------------------------------------------- chip 2: video input

const isPrintable = (byte) => (byte >= 0x20 && byte < 0x7f) || byte === 10 || byte === 13;

/** Counts the constants that point to the start of a text in the SRAM data at this offset. */
function countTextPointers(image, constants, offset, sramEnd) {
  let count = 0;
  for (const address of new Set(constants.map(({ value }) => value))) {
    if (address < SRAM_ADDRESS || address >= sramEnd) continue;
    const start = address - SRAM_ADDRESS + offset;
    let end = start;
    while (isPrintable(image[end])) end++;
    if (image[start - 1] === 0 && end - start >= 3 && image[end] === 0) count++;
  }
  return count;
}

/** Jump tables in the data hold absolute code addresses, which give the load address. */
function findLoadAddress(image, offset, size) {
  let high = 0;
  let low = 0;
  for (let at = offset; at + 4 <= Math.min(offset + size, image.length); at += 4) {
    const value = image.readUInt32LE(at);
    if (value > HIGH_LOAD_ADDRESS + 0x1000 && value < HIGH_LOAD_ADDRESS + image.length) high++;
    if (value > 0x1000 && value < image.length) low++;
  }
  return high > 16 && high > low / 4 ? HIGH_LOAD_ADDRESS : 0;
}

/**
 * The end of these images is the initial contents of SRAM. Its size is where the startup code begins to
 * clear memory, and it ends at the image end rounded up to 16 bytes. Only used if code points to texts in it.
 */
function findSramData(image) {
  const constants = findConstants(image);
  const clearStart = constants.find(
    ({ at, register, value }) => at > 0x100 && at < 0x200 && register === 3 && value >= SRAM_ADDRESS,
  );
  if (!clearStart) return null;
  const size = clearStart.value - SRAM_ADDRESS;
  const offset = ((image.length + 15) & ~15) - size;
  if (size === 0 || offset < 0x1000) return null;
  const textPointers = countTextPointers(image, constants, offset, clearStart.value);
  if (!textPointers) return null; // the main program: its image ends in code
  return { offset, size, textPointers, base: findLoadAddress(image, offset, size) };
}

function videoParts(flash) {
  const parts = [];
  for (const [name, start, end] of [
    ['main', 0, 0x8ff00],
    ['secu_r2', 0x90000, 0x9fe00],
    ['boot', 0xa0000, 0xb0000],
  ]) {
    if (!startsWithReset(flash, start)) continue;
    const data = trimmed(flash, start, end);
    const sram = findSramData(data);
    const base = sram?.base ?? 0;
    const used = sram?.size ?? 0;
    const setup = [entry(base + RESET_OFFSET), MMIO];
    if (sram) {
      const source = hex(base + sram.offset);
      setup.push(`copy:sram_data:${hex(SRAM_ADDRESS)}:${source}:${hex(sram.size)}`);
      console.log(
        `  ${name}: initial SRAM data at ${hex(sram.offset)}, ${hex(sram.size)} bytes, ` +
          `${sram.textPointers} string pointers match, load address ${hex(base)}`,
      );
    }
    setup.push(block('sram', SRAM_ADDRESS + used, SRAM_SIZE - used));
    parts.push({ name, language: AEON, base, data, setup });
  }
  return parts;
}

// ---------------------------------------------------------------------------------------- main

function main([file, outputFolder]) {
  if (!outputFolder) fail('usage: node parts.js dump.bin outDir');
  const flash = fs.readFileSync(file);
  const banks = findBanks(flash);
  let parts;
  if (banks.length) {
    parts = [...bootParts(flash, file), ...banks.flatMap((bank) => bankParts(flash, bank))];
  } else if (flash.includes(VIDEO_CHIP_TEXT)) {
    parts = videoParts(flash);
  } else {
    fail(`${file}: not a known LG scaler or video chip dump`);
  }
  const lines = parts.map(({ name, language, base, data, setup }) => {
    writeFile(path.join(outputFolder, name + '.bin'), data);
    return [name, language, hex(base), hex(base + data.length), ...setup].join('\t');
  });
  writeFile(path.join(outputFolder, 'parts.tsv'), lines.join('\n') + '\n');
}

runTool(main);
