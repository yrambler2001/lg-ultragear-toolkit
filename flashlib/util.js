'use strict';

const fs = require('fs');
const path = require('path');

const hex = (number, digits = 6) => number.toString(16).padStart(digits, '0');
const alignUp = (number, step) => Math.ceil(number / step) * step;

function fail(message) {
  throw new Error(message);
}

function writeFile(file, data) {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, data);
}

function writeJson(file, value) {
  writeFile(file, JSON.stringify(value, null, 2) + '\n');
}

/** Runs a command line tool; problems become a message and exit code 1. */
function runTool(main) {
  try {
    main(process.argv.slice(2));
  } catch (error) {
    console.error('Error: ' + error.message);
    process.exitCode = 1;
  }
}

module.exports = { hex, alignUp, fail, writeFile, writeJson, runTool };
