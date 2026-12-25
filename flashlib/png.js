'use strict';
/* A small PNG reader and writer, so that no packages are needed. Pixels are RGBA, 8 bits each. */

const fs = require('fs');
const zlib = require('zlib');
const { fail } = require('./util.js');

const SIGNATURE = Buffer.from('89504e470d0a1a0a', 'hex');
const COLOR_GRAY = 0;
const COLOR_RGB = 2;
const COLOR_PALETTE = 3;
const COLOR_GRAY_ALPHA = 4;
const COLOR_RGBA = 6;
const CHANNELS = {
  [COLOR_GRAY]: 1,
  [COLOR_RGB]: 3,
  [COLOR_PALETTE]: 1,
  [COLOR_GRAY_ALPHA]: 2,
  [COLOR_RGBA]: 4,
};

function encodeChunk(type, data) {
  const body = Buffer.concat([Buffer.from(type, 'latin1'), data]);
  const chunk = Buffer.alloc(body.length + 8);
  chunk.writeUInt32BE(data.length, 0);
  body.copy(chunk, 4);
  chunk.writeUInt32BE(zlib.crc32(body), body.length + 4);
  return chunk;
}

function encodePng(width, height, rgba) {
  const stride = width * 4;
  const lines = Buffer.alloc((stride + 1) * height); // the first byte of a line is the filter, 0 = none
  for (let y = 0; y < height; y++) {
    rgba.copy(lines, y * (stride + 1) + 1, y * stride, (y + 1) * stride);
  }
  const header = Buffer.alloc(13);
  header.writeUInt32BE(width, 0);
  header.writeUInt32BE(height, 4);
  header.set([8, COLOR_RGBA, 0, 0, 0], 8);
  return Buffer.concat([
    SIGNATURE,
    encodeChunk('IHDR', header),
    encodeChunk('IDAT', zlib.deflateSync(lines)),
    encodeChunk('IEND', Buffer.alloc(0)),
  ]);
}

function readChunks(png) {
  const imageData = [];
  let palette = null;
  let transparency = null;
  for (let position = 8; position + 12 <= png.length;) {
    const length = png.readUInt32BE(position);
    const type = png.toString('latin1', position + 4, position + 8);
    const data = png.subarray(position + 8, position + 8 + length);
    if (type === 'IDAT') imageData.push(data);
    else if (type === 'PLTE') palette = data;
    else if (type === 'tRNS') transparency = data;
    position += 12 + length;
  }
  return { imageData: Buffer.concat(imageData), palette, transparency };
}

/** The Paeth predictor of the PNG specification. */
function paeth(left, above, aboveLeft) {
  const estimate = left + above - aboveLeft;
  const toLeft = Math.abs(estimate - left);
  const toAbove = Math.abs(estimate - above);
  const toAboveLeft = Math.abs(estimate - aboveLeft);
  if (toLeft <= toAbove && toLeft <= toAboveLeft) return left;
  return toAbove <= toAboveLeft ? above : aboveLeft;
}

const FILTERS = [
  () => 0,
  (left) => left,
  (_left, above) => above,
  (left, above) => (left + above) >> 1,
  paeth,
];

function removeFilters(lines, stride, height, channels, file) {
  const samples = Buffer.alloc(stride * height);
  for (let y = 0; y < height; y++) {
    const start = y * (stride + 1);
    const predict = FILTERS[lines[start]];
    if (!predict) fail(`${file}: bad PNG filter`);
    for (let x = 0; x < stride; x++) {
      const at = y * stride + x;
      const left = x >= channels ? samples[at - channels] : 0;
      const above = y ? samples[at - stride] : 0;
      const aboveLeft = x >= channels && y ? samples[at - stride - channels] : 0;
      samples[at] = lines[start + 1 + x] + predict(left, above, aboveLeft);
    }
  }
  return samples;
}

/** Returns a function that turns the samples of one pixel into [r, g, b, a]. */
function pixelDecoder(colorType, palette, transparency, file) {
  // without an alpha channel, one single colour can be declared transparent
  const isTransparent = (...color) =>
    transparency && color.every((value, i) => transparency.readUInt16BE(i * 2) === value);
  switch (colorType) {
    case COLOR_PALETTE:
      return ([index]) => {
        if (!palette || index * 3 + 2 >= palette.length) fail(`${file}: bad palette`);
        const alpha = transparency && index < transparency.length ? transparency[index] : 255;
        return [...palette.subarray(index * 3, index * 3 + 3), alpha];
      };
    case COLOR_GRAY:
      return ([gray]) => [gray, gray, gray, isTransparent(gray) ? 0 : 255];
    case COLOR_GRAY_ALPHA:
      return ([gray, alpha]) => [gray, gray, gray, alpha];
    case COLOR_RGB:
      return ([r, g, b]) => [r, g, b, isTransparent(r, g, b) ? 0 : 255];
    default:
      return (samples) => samples;
  }
}

/** Reads what usual image editors write. Returns { width, height, rgba }. */
function readPng(file) {
  const png = fs.readFileSync(file);
  if (png.length < 33 || !png.subarray(0, 8).equals(SIGNATURE)) fail(`${file}: not a PNG`);
  const width = png.readUInt32BE(16);
  const height = png.readUInt32BE(20);
  const [depth, colorType, , , interlaced] = png.subarray(24, 29);
  const channels = CHANNELS[colorType];
  if (depth !== 8 || !channels || interlaced) {
    fail(`${file}: save it as a non-interlaced PNG with 8 bits per channel`);
  }
  const { imageData, palette, transparency } = readChunks(png);
  const lines = zlib.inflateSync(imageData);
  const stride = width * channels;
  if (lines.length < (stride + 1) * height) fail(`${file}: truncated PNG`);
  const samples = removeFilters(lines, stride, height, channels, file);

  const decode = pixelDecoder(colorType, palette, transparency, file);
  const rgba = Buffer.alloc(width * height * 4);
  for (let i = 0; i < width * height; i++) {
    rgba.set(decode(samples.subarray(i * channels, (i + 1) * channels)), i * 4);
  }
  return { width, height, rgba };
}

/** Like readPng, but the size must be the one the firmware expects. */
function readPngOfSize(file, width, height) {
  const image = readPng(file);
  if (image.width !== width || image.height !== height) {
    fail(`${file}: must stay ${width}x${height}, is ${image.width}x${image.height}`);
  }
  return image;
}

module.exports = { encodePng, readPng, readPngOfSize };
