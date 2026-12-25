'use strict';

const CRC32_TABLE = new Uint32Array(256);
const CRC16_TABLE = new Uint16Array(256);

for (let index = 0; index < 256; index++) {
  let long = (index << 24) >>> 0;
  let short = index << 8;
  for (let bit = 0; bit < 8; bit++) {
    long = ((long << 1) ^ (long >>> 31 ? 0x04c11db7 : 0)) >>> 0;
    short = ((short << 1) ^ (short & 0x8000 ? 0x8005 : 0)) & 0xffff;
  }
  CRC32_TABLE[index] = long;
  CRC16_TABLE[index] = short;
}

/** CRC-32 of the firmware: polynomial 04c11db7, most significant bit first, start value 0. */
function crc32(data, value = 0) {
  for (const byte of data) value = ((value << 8) ^ CRC32_TABLE[(value >>> 24) ^ byte]) >>> 0;
  return value;
}

/** CRC-16 of the resources: polynomial 8005, most significant bit first, start value 0. */
function crc16(data) {
  let value = 0;
  for (const byte of data) value = ((value << 8) & 0xffff) ^ CRC16_TABLE[(value >> 8) ^ byte];
  return value;
}

module.exports = { crc32, crc16 };
