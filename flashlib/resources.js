'use strict';
/*
 * Resources of the menu: fonts, packs of images and packs of texts.
 *
 * For each type, unpack() writes readable files into a folder and returns a short description, and
 * applyEdits() puts changed files back. It returns the new data and calls log(file) for every change.
 */

const fs = require('fs');
const path = require('path');
const { encodePng, readPngOfSize } = require('./png.js');
const { hex, alignUp, fail, writeFile, writeJson } = require('./util.js');

// ---------------------------------------------------------------------------------------- font

// u32le: magic, version, glyphs, cell width, cell height, 1, 1, metrics, character map, ranges,
// bytes per cell, bitmap, bitmap size
const FONT_COLUMNS = 32;
const FONT_BACKGROUND = [40, 40, 60, 255];

function parseFont(data) {
  const field = (index) => data.readUInt32LE(index * 4);
  const font = {
    count: field(2),
    cellWidth: field(3),
    characterMap: field(8),
    rangeCount: field(9),
    bitmap: field(11),
    bitmapSize: field(12),
    glyphs: [],
  };
  const metrics = field(7);
  let offset = font.bitmap;
  for (let index = 0; index < font.count; index++) {
    const at = metrics + index * 4;
    const [x, width, y, rows] = data.subarray(at, at + 4);
    font.glyphs.push({ x, width, y, rows, offset });
    offset += (rows * font.cellWidth) / 2; // 4 bits per pixel
  }
  font.end = offset;
  font.cellHeight = Math.max(...font.glyphs.map((glyph) => glyph.y + glyph.rows));
  font.sheetWidth = FONT_COLUMNS * (font.cellWidth + 1);
  font.sheetHeight = Math.ceil(font.count / FONT_COLUMNS) * (font.cellHeight + 1);
  return font;
}

/** Calls visit(pixel in the sheet, byte in the font, is the low half of the byte). */
function forEachGlyphPixel(font, visit) {
  font.glyphs.forEach((glyph, index) => {
    const left = (index % FONT_COLUMNS) * (font.cellWidth + 1);
    const top = Math.floor(index / FONT_COLUMNS) * (font.cellHeight + 1) + glyph.y;
    for (let y = 0; y < glyph.rows; y++) {
      for (let x = 0; x < font.cellWidth; x++) {
        const byte = glyph.offset + (y * font.cellWidth) / 2 + (x >> 1);
        visit((top + y) * font.sheetWidth + left + x, byte, x % 2 === 1);
      }
    }
  });
}

/** glyph -> character codes */
function readCharacterMap(data, font) {
  const codes = Array.from({ length: font.count }, () => []);
  for (let range = 0; range < font.rangeCount; range++) {
    const at = font.characterMap + range * 6;
    const [first, last, glyph] = [0, 2, 4].map((offset) => data.readUInt16LE(at + offset));
    for (let code = first; code <= last; code++) codes[glyph + code - first]?.push(code);
  }
  return codes;
}

const font = {
  unpack(data, folder) {
    const parsed = parseFont(data);
    if (parsed.end !== parsed.bitmap + parsed.bitmapSize || parsed.end > data.length) {
      fail(`${folder}: unexpected font layout`);
    }
    const { count, cellWidth, cellHeight, sheetWidth, sheetHeight, glyphs } = parsed;
    const sheet = Buffer.alloc(sheetWidth * sheetHeight * 4);
    for (let pixel = 0; pixel < sheetWidth * sheetHeight; pixel++) {
      sheet.set(FONT_BACKGROUND, pixel * 4);
    }
    forEachGlyphPixel(parsed, (pixel, byte, isLowHalf) => {
      const value = (isLowHalf ? data[byte] & 15 : data[byte] >> 4) * 17;
      sheet.set([value, value, value, 255], pixel * 4);
    });
    writeFile(path.join(folder, 'glyphs.png'), encodePng(sheetWidth, sheetHeight, sheet));

    const codes = readCharacterMap(data, parsed);
    writeJson(path.join(folder, 'font.json'), {
      glyphs: count,
      cell: [cellWidth, cellHeight],
      bitsPerPixel: 4,
      columnsInSheet: FONT_COLUMNS,
      map: glyphs.map(({ x, y, width, rows }, glyph) => ({
        glyph,
        x,
        y,
        width,
        height: rows,
        codepoints: codes[glyph].map((code) => 'U+' + hex(code, 4).toUpperCase()),
        text: String.fromCharCode(...codes[glyph]),
      })),
    });
    return `font: ${count} glyphs ${cellWidth}x${cellHeight}`;
  },

  applyEdits(current, original, folder, log) {
    const file = path.join(folder, 'glyphs.png');
    if (!fs.existsSync(file)) return current;
    const parsed = parseFont(original);
    const { rgba } = readPngOfSize(file, parsed.sheetWidth, parsed.sheetHeight);
    const bitmap = Buffer.alloc(parsed.bitmapSize);
    forEachGlyphPixel(parsed, (pixel, byte, isLowHalf) => {
      const [r, g, b] = rgba.subarray(pixel * 4, pixel * 4 + 3);
      const value = Math.round((r + g + b) / 3 / 17);
      bitmap[byte - parsed.bitmap] |= isLowHalf ? value : value << 4;
    });
    if (!bitmap.equals(original.subarray(parsed.bitmap, parsed.bitmap + parsed.bitmapSize))) {
      bitmap.copy(current, parsed.bitmap);
      log('glyphs.png');
    }
    return current;
  },
};

// ------------------------------------------------------------------------------ packs ("MST\0")

// u32be: magic, offset of the data, size of the data, type
const PACK_DATA_OFFSET = 4;
const PACK_DATA_SIZE = 8;
const PACK_TYPE = 12;
const PACK_DATA_SIZE_AGAIN = 0x12;
const PACK_COUNT = 64;
const TYPE_IMAGES = 1;
const TYPE_TEXTS = 2;

// -------------------------------------------------------------------------------------- images

// u16be count, then width and height of every image, then one format byte for every image
const IMAGE_SIZES = 66;
const IMAGE_ALIGNMENT = 8;

const scale = (value, from, to) => Math.round((value * to) / from);

const RGB565 = {
  bytesPerPixel: 2,
  decode(data, at) {
    const value = data.readUInt16LE(at);
    return [scale(value >> 11, 31, 255), scale((value >> 5) & 63, 63, 255), scale(value & 31, 31, 255), 255];
  },
  encode(data, at, [r, g, b]) {
    const value = (scale(r, 255, 31) << 11) | (scale(g, 255, 63) << 5) | scale(b, 255, 31);
    data.writeUInt16LE(value, at);
  },
};
const BGRA = {
  bytesPerPixel: 4,
  decode: (data, at) => [data[at + 2], data[at + 1], data[at], data[at + 3]],
  encode: (data, at, [r, g, b, a]) => data.set([b, g, r, a], at),
};
const IMAGE_FORMATS = { 1: RGB565, 4: BGRA };

function parseImages(data) {
  const count = data.readUInt16BE(PACK_COUNT);
  const formats = IMAGE_SIZES + count * 4;
  let offset = data.readUInt32BE(PACK_DATA_OFFSET);
  const tableOk = formats + count === offset;
  const list = Array.from({ length: count }, (_, index) => {
    const width = data.readUInt16BE(IMAGE_SIZES + index * 4);
    const height = data.readUInt16BE(IMAGE_SIZES + index * 4 + 2);
    const formatNumber = data[formats + index];
    const format = IMAGE_FORMATS[formatNumber];
    const size = width * height * (format?.bytesPerPixel ?? 0);
    const file = `${String(index).padStart(3, '0')}_${width}x${height}.png`;
    const image = { file, width, height, formatNumber, format, offset, size };
    offset += alignUp(size, IMAGE_ALIGNMENT);
    return image;
  });
  return { list, tableOk, end: offset };
}

const images = {
  unpack(data, folder, warn) {
    const { list, tableOk, end } = parseImages(data);
    if (!tableOk) fail(`${folder}: unexpected image table`);
    list.forEach(({ file, width, height, formatNumber, format, offset, size }, index) => {
      if (!format || offset + size > data.length) {
        fail(`${folder}: image ${index} has unknown format ${formatNumber} or is truncated`);
      }
      const rgba = Buffer.alloc(width * height * 4);
      for (let pixel = 0; pixel < width * height; pixel++) {
        rgba.set(format.decode(data, offset + pixel * format.bytesPerPixel), pixel * 4);
      }
      writeFile(path.join(folder, file), encodePng(width, height, rgba));
    });
    if (end !== data.length) warn(`${folder}: images end at ${end}, expected ${data.length}`);
    const index = list.map(({ file, width, height, formatNumber, offset }) => ({
      file,
      width,
      height,
      format: formatNumber,
      offset: '0x' + hex(offset),
    }));
    writeJson(path.join(folder, 'images.json'), index);
    return `images: ${list.length}`;
  },

  applyEdits(current, original, folder, log) {
    for (const { file, width, height, format, offset, size } of parseImages(original).list) {
      const fullName = path.join(folder, file);
      if (!format || !fs.existsSync(fullName)) continue;
      const { rgba } = readPngOfSize(fullName, width, height);
      const encoded = Buffer.alloc(size);
      for (let pixel = 0; pixel < width * height; pixel++) {
        const color = rgba.subarray(pixel * 4, pixel * 4 + 4);
        format.encode(encoded, pixel * format.bytesPerPixel, color);
      }
      if (encoded.equals(original.subarray(offset, offset + size))) continue;
      encoded.copy(current, offset);
      log(file);
    }
    return current;
  },
};

// --------------------------------------------------------------------------------------- texts

// u32be: number of languages, then the offset of a table for each language: number of texts,
// then the start of every text and the end of the last one. The texts are UTF-16LE with a final zero.
function parseTexts(data) {
  const languageCount = data.readUInt32BE(PACK_COUNT);
  return Array.from({ length: languageCount }, (_, language) => {
    const table = data.readUInt32BE(PACK_COUNT + 4 + language * 4);
    return { positions: table + 4, count: data.readUInt32BE(table) };
  });
}

const texts = {
  // the whole file is rebuilt, so data.bin cannot be edited at the same time
  rebuildsEverything: true,

  unpack(data, folder) {
    const start = data.readUInt32BE(PACK_DATA_OFFSET);
    const languages = parseTexts(data).map(({ positions, count }) => {
      if (positions + 4 + count * 4 > start) fail(`${folder}: unexpected text table`);
      const position = (index) => start + data.readUInt32BE(positions + index * 4);
      return Array.from({ length: count }, (_, index) =>
        data.toString('utf16le', position(index), position(index + 1)).replace(/\0+$/, ''),
      );
    });
    writeJson(path.join(folder, 'texts.json'), languages);
    return `texts: ${languages.map((list) => list.length).join(' + ')}`;
  },

  applyEdits(current, original, folder, log) {
    const file = path.join(folder, 'texts.json');
    if (!fs.existsSync(file)) return current;
    const languages = JSON.parse(fs.readFileSync(file, 'utf8'));
    const tables = parseTexts(original);
    if (!Array.isArray(languages) || languages.length !== tables.length) {
      fail(`${file}: number of languages must not change`);
    }
    const head = Buffer.from(original.subarray(0, original.readUInt32BE(PACK_DATA_OFFSET)));
    const encoded = [];
    let position = 0;
    languages.forEach((list, language) => {
      const { positions, count } = tables[language];
      if (list.length !== count) fail(`${file}: number of texts must not change`);
      list.forEach((text, index) => {
        head.writeUInt32BE(position, positions + index * 4);
        encoded.push(Buffer.from(text + '\0', 'utf16le'));
        position += encoded.at(-1).length;
      });
      head.writeUInt32BE(position, positions + count * 4);
    });
    head.writeUInt32BE(position, PACK_DATA_SIZE);
    head.writeUInt32BE(position, PACK_DATA_SIZE_AGAIN);
    const result = Buffer.concat([head, ...encoded]);
    if (result.equals(original)) return current;
    log('texts.json');
    return result;
  },
};

/** The handler for a resource, or null if its type is unknown. */
function resourceType(data) {
  const magic = data.toString('latin1', 0, 4);
  if (magic === 'tNoF') return font;
  if (magic !== 'MST\0') return null;
  return { [TYPE_IMAGES]: images, [TYPE_TEXTS]: texts }[data.readUInt32BE(PACK_TYPE)] ?? null;
}

module.exports = { resourceType };
