'use strict';
/* EDID: what a monitor tells the computer about itself. Blocks of 128 bytes with a checksum each. */

const { hex } = require('./util.js');

const MAGIC = Buffer.from('00ffffffffffff00', 'hex');
const BLOCK = 128;
const EXTENSION_COUNT = 126;
const DESCRIPTORS = [54, 72, 90, 108];
const DESCRIPTOR_NAME = 0xfc;
const DESCRIPTOR_SERIAL = 0xff;
const DESCRIPTOR_RANGE = 0xfd;
const DISPLAY_ID_EXTENSION = 0x70;
const MAX_DISPLAY_ID_LENGTH = 121;

const byteSum = (data) => data.reduce((sum, byte) => sum + byte, 0) & 0xff;
const edidSize = (flash, offset) => BLOCK * (1 + flash[offset + EXTENSION_COUNT]);

/** Returns the offsets and contents of all EDIDs with a valid first block. */
function findEdids(flash) {
  const found = [];
  for (let offset = flash.indexOf(MAGIC); offset >= 0; offset = flash.indexOf(MAGIC, offset + 1)) {
    if (offset + BLOCK > flash.length) break;
    if (byteSum(flash.subarray(offset, offset + BLOCK)) !== 0) continue;
    const size = edidSize(flash, offset);
    if (offset + size <= flash.length) {
      found.push({ offset, data: flash.subarray(offset, offset + size) });
    }
  }
  return found;
}

function manufacturer(edid) {
  const packed = edid.readUInt16BE(8); // three letters of 5 bits, A = 1
  const letters = [10, 5, 0].map((shift) => 64 + ((packed >> shift) & 31));
  return String.fromCharCode(...letters);
}

function describeTiming(edid, at) {
  const width = edid[at + 2] | ((edid[at + 4] & 0xf0) << 4);
  const height = edid[at + 5] | ((edid[at + 7] & 0xf0) << 4);
  const totalWidth = width + (edid[at + 3] | ((edid[at + 4] & 0x0f) << 8));
  const totalHeight = height + (edid[at + 6] | ((edid[at + 7] & 0x0f) << 8));
  const pixelClock = edid.readUInt16LE(at) * 1e4;
  return `${width}x${height}@${(pixelClock / (totalHeight * totalWidth)).toFixed(2)}`;
}

function verticalRange(edid, at) {
  const flags = edid[at + 4]; // the limits can be raised by 255
  return [edid[at + 5] + ((flags & 3) === 3 ? 255 : 0), edid[at + 6] + (flags & 2 ? 255 : 0)];
}

function describeEdid({ offset, data }) {
  const blocks = Array.from({ length: data.length / BLOCK }, (_, i) =>
    data.subarray(i * BLOCK, (i + 1) * BLOCK),
  );
  const info = {
    offset: '0x' + hex(offset),
    size: data.length,
    manufacturer: manufacturer(data),
    product: '0x' + hex(data.readUInt16LE(10), 4),
    version: `${data[18]}.${data[19]}`,
    checksumsOk: blocks.every((block) => byteSum(block) === 0),
  };
  for (const at of DESCRIPTORS) {
    if (data.readUInt16LE(at)) {
      info.preferred ??= describeTiming(data, at);
      continue;
    }
    const text = data
      .toString('latin1', at + 5, at + 18)
      .split('\n')[0]
      .trim();
    const type = data[at + 3];
    if (type === DESCRIPTOR_NAME) info.name = text;
    if (type === DESCRIPTOR_SERIAL) info.serial = text;
    if (type === DESCRIPTOR_RANGE) info.verticalHz = verticalRange(data, at);
  }
  return info;
}

/** Returns a copy with correct checksums. */
function fixChecksums(source) {
  const edid = Buffer.from(source);
  const setChecksum = (start, at) => {
    edid[at] = -byteSum(edid.subarray(start, at)) & 0xff;
  };
  for (let block = 0; block < edid.length; block += BLOCK) {
    const isDisplayId = block > 0 && edid[block] === DISPLAY_ID_EXTENSION;
    if (isDisplayId && edid[block + 2] <= MAX_DISPLAY_ID_LENGTH) {
      setChecksum(block + 1, block + 5 + edid[block + 2]); // the section has its own checksum
    }
    setChecksum(block, block + BLOCK - 1);
  }
  return edid;
}

module.exports = { edidSize, findEdids, describeEdid, fixChecksums };
