'use strict';
/* Splits a flash into its used regions, and names the known ones. */

const { findBanks } = require('./scaler.js');

const PAGE = 0x100;
const MAX_GAP = 0x400; // smaller unused gaps do not split a region

const BANK = [0x010000, 0x740000]; // an image; everything else is shared by the banks
const RESOURCES = 0x1b0000;
const MONITOR_DATA = 0xfd0000;

// [start, end, name]
const LABELS = {
  scaler: [
    [0x000000, 0x010000, 'boot_and_pm51'],
    [0x011000, 0x01d400, 'code_11000'],
    [0x021000, 0x02b900, 'code_21000'],
    [0x031000, 0x034000, 'config_and_resource_table'],
    [0x034800, 0x195b00, 'main_app_packed'],
    [0x1b0000, 0x1d0000, 'secu_r2_hdcp'],
    [0x1d0000, 0x740000, 'resources_packed'],
    [0xfd0000, 0xfe0000, 'table_fd4000'],
    [0xff0000, 0xffc000, 'panel_tables'],
    [0xffc000, 0xffe000, 'settings'],
    [0xffe000, 0xfff000, 'secure_store'],
    [0xfff000, 0x1000000, 'settings_backup'],
  ],
  video: [
    [0x000000, 0x08f000, 'main_code'],
    [0x08f000, 0x0b0000, 'secu_r2_hdcp'],
    [0x0e4000, 0x0e5000, 'secure_store'],
    [0x0fe000, 0x0ff000, 'settings'],
    [0x10c000, 0x10e000, 'edid_dp'],
    [0x114000, 0x115000, 'edid_hdmi_a'],
    [0x116000, 0x117000, 'edid_hdmi_b'],
  ],
};

function bankLabels({ base, name, partial }) {
  let labels = LABELS.scaler.filter(([start]) => start >= BANK[0] && start < BANK[1]);
  if (partial) {
    labels = labels.filter(([start]) => start < RESOURCES);
    labels.push([RESOURCES, BANK[1], 'overwritten_area']);
  }
  labels.push([...BANK, 'image']); // whatever has no better name
  return labels.map(([start, end, label]) => [base + start, base + end, `${name}_${label}`]);
}

function labelsFor(flash, kind) {
  const labels = LABELS[kind] ?? [];
  const banks = kind === 'scaler' ? findBanks(flash) : [];
  if (banks.length < 2) return labels;
  const shared = labels.filter(([start]) => start < BANK[0] || start >= MONITOR_DATA);
  return [...shared, ...banks.flatMap(bankLabels)];
}

function isBlank(page) {
  const first = page[0];
  return (first === 0 || first === 0xff) && page.every((byte) => byte === first);
}

/** Returns [{ start, end, label }]. */
function findRegions(flash, kind) {
  const labels = labelsFor(flash, kind);
  const regions = [];
  for (let offset = 0; offset < flash.length; offset += PAGE) {
    const page = flash.subarray(offset, offset + PAGE);
    if (isBlank(page)) continue;
    const label = labels.find(([start, end]) => offset >= start && offset < end)?.[2];
    const last = regions.at(-1);
    if (last && last.label === label && offset - last.end <= MAX_GAP) last.end = offset + page.length;
    else regions.push({ start: offset, end: offset + page.length, label });
  }
  return regions;
}

module.exports = { findRegions };
