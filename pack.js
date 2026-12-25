#!/usr/bin/env node
'use strict';
/* Rebuilds flash images from the folders made by unpack.js. */

const crypto = require('crypto');
const fs = require('fs');
const path = require('path');
const { applyEdids, applyRegions, packScaler } = require('./flashlib/pack-bank.js');
const { findBanks } = require('./flashlib/scaler.js');
const { fail, writeFile, runTool } = require('./flashlib/util.js');

const USAGE = `usage: node pack.js [-o outDir] [--base original.bin] [unpackedChipDir ...]

Default: every chip folder in ./unpacked, originals from ./fw, output ./packed.
The original dump is the base: only files that differ from it are applied, so an unedited folder gives a
byte-identical image.

Edits that are picked up (later ones win):
  regions/*.bin                      same size only
  edid/*.bin                         same size only, checksums are fixed
  main_app/main_app.bin, main_app/edid/*.bin
  resources/<id>/data.bin, NNN_WxH.png, glyphs.png, texts.json
Dumps with two firmware images have main_app and resources in bank_a/ and bank_b/. A bank whose resources
were overwritten by an update only takes main_app edits; if resources of the other bank move, its
resource table is updated to match.
Ignored: strings.txt, *.raw and the other JSON files (they are reports).`;

const sha256 = (data) => crypto.createHash('sha256').update(data).digest('hex');

function countDifferences(a, b) {
  let count = 0;
  for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) count++;
  return count;
}

/** The dump the folder was made from. */
function readOriginal(folder, info, baseFile) {
  if (!fs.existsSync(baseFile)) fail(`original dump ${baseFile} not found, give it with --base`);
  const original = fs.readFileSync(baseFile);
  if (sha256(original) !== info.sha256) {
    fail(`${baseFile} is not the dump that ${folder} was made from`);
  }
  const names = (banks) => banks.map(({ name }) => name).join();
  const banks = info.kind === 'scaler' ? findBanks(original) : [];
  if (banks.length > 1 && names(banks) !== names(info.banks ?? [])) {
    fail(`${folder} was made by an older unpack.js, unpack the dump again`);
  }
  return original;
}

function packFolder(folder, outputFolder, base) {
  const info = JSON.parse(fs.readFileSync(path.join(folder, 'info.json'), 'utf8'));
  const baseFile = base ?? path.join(__dirname, 'fw', info.source);
  const original = readOriginal(folder, info, baseFile);
  console.log(`\n${folder} (base ${baseFile})`);

  const flash = Buffer.from(original);
  let changes = 0;
  const log = (file) => {
    changes++;
    console.log('  changed: ' + file);
  };
  applyRegions(flash, original, path.join(folder, 'regions'), log);
  applyEdids(flash, original, path.join(folder, 'edid'), log);
  if (info.kind === 'scaler') packScaler(flash, original, folder, log);

  const output = path.join(outputFolder, `${path.parse(info.source).name}_packed.bin`);
  if (fs.existsSync(output) && fs.realpathSync(output) === fs.realpathSync(baseFile)) {
    fail('refusing to overwrite the original dump');
  }
  writeFile(output, flash);
  const different = countDifferences(flash, original);
  const result = different ? `${different} bytes differ from the original` : 'identical to the original';
  console.log(`  ${changes} change(s), ${result} -> ${output}`);
}

function unpackedFolders() {
  const root = path.join(__dirname, 'unpacked');
  if (!fs.existsSync(root)) return [];
  const folders = fs.readdirSync(root).map((name) => path.join(root, name));
  return folders.filter((folder) => fs.existsSync(path.join(folder, 'info.json')));
}

function main(args) {
  let folders = [];
  let output = path.join(__dirname, 'packed');
  let base = null;
  while (args.length) {
    const argument = args.shift();
    if (argument === '-h' || argument === '--help') {
      console.log(USAGE);
      return;
    }
    if (argument === '-o' || argument === '--base') {
      if (!args.length) fail(`${argument} needs a value`);
      if (argument === '-o') output = path.resolve(args.shift());
      else base = args.shift();
    } else {
      folders.push(argument);
    }
  }
  if (!folders.length) folders = unpackedFolders();
  if (!folders.length) fail('nothing to pack');
  if (base && folders.length > 1) fail('--base works with one chip folder at a time');
  for (const folder of folders) packFolder(folder, output, base);
}

runTool(main);
