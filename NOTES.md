# LG 27GP95R / 27GP950 firmware notes

Confidence labels:
- **Verified**: checked against the dumps, or tried by the owner.
- **Likely**: fits the data, not proven.
- **Unknown**: open question.

## Status

| Topic | State |
|---|---|
| Disassembly and C pseudocode | Works for all programs (`bin2src/`), see `bin2src/README.md` |
| Unpack both models | Works (`unpack.js`) |
| Repack both models | Works, unedited round trip is byte-identical (`pack.js`) |
| Flashing a repacked image | **Works over USB on the 27GP95R** (2026-12-23) **and the 27GP950** (2026-12-24) with `usb-update/lgflash.py`: both start normally |
| Service menu | Sequence found, owner confirmed it works |
| Colour after panel swap | Calibration slots found; LG Calibration Studio not tried yet |
| Brightness code | Found: DDC/CI and backlight path traced, 0% = level 20 of 109 (panel table). **Confirmed on both:** changing it works |
| Brightness below 0% | **Works on both monitors** by lowering the LED current, with a fade and light control over DDC/CI. How to use it: `README.md` |

## Files

| File in `fw/` | Chip | Size | SHA-256 |
|---|---|---|---|
| `27gp95r 1.bin` | scaler | 16 MiB | `9b3c6adc7efa148349ee22d878616bbde00b16eca18f88f90d7c3845d3126767` |
| `27gp95r 2.bin` | video input / HDCP | 2 MiB | `726842a81e2bd0251f42df02dc71b59f3571727687477b30cbb99dae491b3d28` |
| `27gp950 1.bin` | scaler | 16 MiB | `3194355450954c6278b785668a19a71c4f6c98de6ea3a7b126187c3bfb7911d8` |
| `27gp950 2.bin` | video input / HDCP | 2 MiB | `2c07659240c5f0307f69ab826a37fdffbaeef8aea4e49b904b1e2fe1d5347c69` |

## Tools

Node 22.2 or newer, no npm packages. Run from the main folder. The originals in `fw/` are only read.

```
node unpack.js [-o outDir] [dump.bin | directory ...]              # default: ./fw -> ./unpacked
node pack.js   [-o outDir] [--base original.bin] [chipFolder ...]  # default: ./unpacked -> ./packed
```

**Running `unpack.js` again overwrites edits in the same output folder.**

`pack.js` starts from the original dump (SHA-256 checked) and applies only files that differ:

| Edit | Rule |
|---|---|
| `resources/*/NNN_WxH.png`, `glyphs.png` | same dimensions, 8-bit, non-interlaced |
| `resources/*/texts.json` | same number of entries |
| `resources/*/data.bin` | edit this or the files made from it, not both |
| `main_app/main_app.bin`, `main_app/edid/*.bin` | a changed app size may not fit in RAM |
| `edid/*.bin` | same size, checksums fixed automatically |
| `regions/*.bin` | same size |

- Ignored: `strings.txt`, `*.raw` and the other JSON files.
- If a resource grows, later ones are moved and the table is updated. Node's zlib packs less
  tightly than LG's compressor, so even small edits can cause this.
- Region names such as `settings` and `panel_tables` are guesses based on the 95R.
- 950 dumps get `bank_a/` and `bank_b/` subfolders (see below).

Tested on scratch copies: image, font, text, app, EDID and shared boot area edits. Checksums were
confirmed by separate Python code for the 16 MiB chip. Not tested:
`main_app/edid/` edits, PNGs saved by a real image editor, and an app whose unpacked size changes.

## Versions

| Image | Version | Hashes in the app | Build stamp |
|---|---|---|---|
| 95R scaler | `00.V322.M24#2` | main `b31066f`, sub `c3989de` | May 2 2022 |
| 950 scaler, bank A | `00.V322.M24#6` | main `22a476d`, sub `00ec980` | Feb 17 2023 |
| 950 scaler, bank B | `00.V322.M24#5` | main `8724da2`, sub `00.V322.M24#3` / `16c93c5` | Sep 21 2022 |
| 95R video chip | - | - | Apr 6 2022 |
| 950 video chip | - | - | Mar 15 2023 |

Each app names its own model in `show resource` and lists the others (27GP850, 32GP850, 40WP95C...).
The panel string `LM270WR8-SSA1` is in the shared code.

## Chip 1: scaler (MStar MST9U4)

| Offset | Contents |
|---|---|
| `000000` | 8051 code (likely power management), then the `SPI BOOT` loader (Dec 3 2020) |
| `010000` | Page that is zeros on the 95R; looks like a bank status on the 950 |
| `011000` | Image header |
| `021000`, `031000` | More code and config |
| `033080` | Resource table |
| `034880` | Main application, raw deflate, about 3.4 MB unpacked |
| `1b0000-1d0000` | `SECU_R2` HDCP firmware (Mar 23 2020) |
| `1d0010-734ed8` | Resources: 16 fonts, 4 image packs (273 images), 1 text pack |
| `fd4000` | Unknown table: about 390 u16le values around 22-40, then a few other fields |
| `ff0000-ff6000` | Colour calibration slots (see below) |
| `ffa000-ffbc00` | Likely settings history: 0x400-byte records with a rising counter |
| `ffc000`, `fff000` | Settings and backup; the serial is in this area |
| `ffe000` | Secure store, probably HDCP keys |

### Image header at `011000` (u32le)

| Offset | Meaning |
|---|---|
| `+00` | app area start (`031080`) |
| `+08` | RAM end = `200000` + app area size |
| `+0c` | app area end |
| `+14` | app CRC32 |
| `+20` | image end (`734ed8`) |

The app area size is also stored in the uncompressed loader stub (95R: at `0321ca`).

### Checksums (verified)

| Checksum | Covers | Stored |
|---|---|---|
| CRC32 | app area, `+00` to `+0c` | LE at `011014` |
| CRC32 | `000000` to image end | BE at image end |
| CRC16 | each resource slot | BE, last 2 bytes of the slot |

- CRC32: poly `04C11DB7`, MSB first, init 0, no final xor.
- CRC16: poly `8005`, MSB first, init 0.
- The image CRC counts the page at `010000` as zeros, whatever it holds now.

### Packed data

- App: raw deflate + u32le unpacked length. **The boot loader reads that length at exactly `end - 6`** (`end` = start +
  size from the stub at `+114a`; `boot_stage2`, `FUN_01000363`) and uses it as the output limit. Too small = no start.
- Resource slot: raw deflate + u32le unpacked length + `beef` + zero padding + CRC16; the total is
  a multiple of 8.
- Resource table: magic `TEL\tX3i\0`. Entries start at +25, 11 bytes each: u16be id, u32be offset,
  u32be size, u8 flag. There are 22; the last (`d000`) is an 8-byte end marker.
- `MST` type 1 (images): at 0x40 u16be count, then u16be width/height pairs, then one format byte
  per image (4 = BGRA, 1 = RGB565 LE). Each image is padded to 8 bytes.
- `MST` type 2 (texts): UTF-16LE. Mostly MStar demo menu text; LG's own menu text was not located.
- `tNoF` (fonts): 4 bits per pixel, glyph height comes from the per-glyph metrics.

### Two banks on the 27GP950

| | Bank A, base `000000` | Bank B, base `7f0000` |
|---|---|---|
| App | newer (`#6`), CRC OK | older (`#5`), CRC OK |
| Resources | overwritten | complete, identical to the 95R's |
| Image CRC | blank (`ffffffff`) | OK |
| Byte at `010000` | `10` | `ff` |

- Offsets inside bank B are relative to its base. `000000-010000` is shared.
- Bank A `1b0000-258000` is an exact copy of this monitor's chip 2 firmware.
- Bank A from `260000` holds leftover resources of another build, `2498` lower than its table expects.
- **Verified**: bank A's app and the chip 2 copy are byte-identical to LG's official 4.07 update (May 2023).
- **From code**: the low digit of the byte at `010000` picks the bank to boot (`0` = A, `1` = B); the high digit `1` makes
  the app read its resources from bank B. The dump has `10`, so it boots A with B's resources. An update writes the spare bank and changes
  this byte last (`usb-update/README.md`). Both resource
  tables are identical, so `pack.js` updates A's table when resources in B move.
- The 95R has one image; the rest of its flash there is blank.

## Chip 2: video input / HDCP (MStar)

Handles HDMI 2.1, DisplayPort, DSC and HDCP.

| Offset | Contents |
|---|---|
| `000000-08f000` | Main code |
| `08f000-0a8000` | `SECU_R2` HDCP firmware (Nov 9 2020) |
| `0e4000` | Secure store |
| `0fe000` | Settings |
| `10c000` | 10 DisplayPort EDIDs, up to 160 Hz |
| `114000`, `116000` | 7 HDMI EDIDs each, up to 144 Hz |
| `0f6000`, `0fa000`, `0fb000` | 950 only: extra EDID copies; `0fa900` and `0fb900` have a bad extension checksum |

- No whole-chip checksum was found, which does not prove there is none.
- The app on chip 1 has 17 EDID templates, identical on both models. The monitor may rewrite the
  EDIDs on chip 2 from them.

## Service menu

1. Turn the monitor off with the joystick, leave it plugged in.
2. Push the joystick **left, left, left, right**.
3. Press the joystick to turn the monitor on.
4. When there is a picture, press the joystick and choose **Menu**.

Source: <https://factory-reset.com/wiki/LG_Monitor_Service_Menu>

Items named next to `SERVICE MENU` in the firmware (some may be hidden):
- Info: versions, temperature, fan, HDCP and EDID checks, `GAMMA / WB`
- Settings: `Tool Option 1-8`, `Module`, `Panel Resolution`, `Output Type`, `OverClock`,
  `Local Dimming`, `Backlight Dimming`, `Init Backlight`, `Calibration`, `Uniformity`,
  `FreeSync Tier`, `Deep Sleep Mode`
- `AGING PANEL`, probably factory burn-in

## Colour calibration

Slots on chip 1 at `ff0000`, `ff2000`, `ff4000` (`ff0000` is blank on the 95R). Inside a slot:

| Offset | Contents |
|---|---|
| `+00c7`, `+095f`, `+11f7` | Tone curve per channel: 256 x u16le, 0-16383. The three are identical |
| `+1a8f` | 3x3 matrix, 9 x u16le, 1024 = 1.0 (likely) |

| Slot | Likely mode | Curve exponent | 95R row sums R/G/B | 950 row sums R/G/B |
|---|---|---|---|---|
| `ff0000` | wide gamut | 1.18 | blank | 0.97 / 0.89 / 0.80 |
| `ff2000` | sRGB | about 0.98 | 0.96 / 0.91 / 0.90 | 0.96 / 0.89 / 0.78 |
| `ff4000` | wide gamut | 1.16 (95R), 1.18 (950) | 0.96 / 0.92 / 0.91 | 0.97 / 0.89 / 0.80 |

- Row sums set the white balance. Off-diagonal values move the primaries, which RGB sliders cannot do.
- The wide-gamut matrices are almost diagonal, so RGB sliders do nearly the same job there.
- **Likely**: if these values were measured on the old panels, they are wrong for the new ones.
- **Unknown**: which picture mode uses which slot, whether they are factory or later values, whether
  the slots have a checksum, and whether the dumps were made before or after the panel swap.

Links: [27GP950 support](https://www.lg.com/us/support/product/lg-27GP950-B.AUS),
[27GP95R support](https://www.lg.com/us/support/product/lg-27GP95R-B.AUS),
[LG software guide](https://gscs-b2c.lge.com/open/downloadFile?fileId=5rJS7W6FkM2gqdcZzM8Zg)

Calibration will not fix uneven brightness or tint across the screen.

## Brightness below 0%

1. **Service menu:** `Init Backlight` and `Backlight Dimming` might be relevant. Their effect is unknown.
2. **Firmware patch, done on both monitors (`README.md`):** lower the LED current, see the next section.
   - Lowering the level alone does not help: below about 17-19 it has no effect. The LED current goes lower.
   - No flicker seen at low current. At brightness 0 the current is 0, so the on-screen menu is dark too.
   - DDC/CI alone (BetterDisplay's hardware brightness) cannot go lower: 0 is its lowest value and the
     firmware turns it into 255.

## How brightness works in the firmware

Everything here was read from the decompiled code. Changing the general table had no effect on the 27GP95R, because it is
overwritten at startup (see below). Changing the panel table does work.
Addresses and line numbers are for `27gp950 1.bin`, bank A, in `src/27gp950_1/bank_a_main.c`. Line numbers
can shift if the file is generated again; the addresses stay.

### From a DDC/CI command to the LEDs

BetterDisplay and similar apps send DDC/CI "Set VCP Feature" (`03`), code `10`, value 0-100.

| Step | Function | Line |
|---|---|---|
| Receive the message. Header `51` = standard DDC/CI, `50` = LG private commands | `FUN_002df688` | 191191 |
| Set VCP: `case '\x10'` is brightness (`12` contrast, `16`/`18`/`1A` RGB gain) | `FUN_002a1ab6` | 128916, case at 128975 |
| Ignore values above 100 | `FUN_002a1983` | 128827 |
| Store the value for the current picture mode | `FUN_0029dfc2` | 125036 |
| Backlight update; reads the stored value through `FUN_0029e4bc` | `FUN_002dd5bd`, `FUN_002da5bf` | 189250, 186479 |
| Work out the target level (single-zone path) | `FUN_002dac0f` | 186795 |
| Curve: 0-100% to a backlight level | `FUN_002daaa3` | 186745 |
| Pick which curve to use | `FUN_002a76dd`, `FUN_002a762f` | 135572 |
| Fade to the new level | `FUN_002dc5dd` | 188317 |
| Queue the level for the LED driver | `FUN_002ab1b3` | 139892 |

- Get VCP `10` is answered by `FUN_002a1fe5` (line 129337), maximum 100.
- LG private command `10` reaches the same storage through `FUN_0029b77f` and `FUN_0029b0e1`.
- `FUN_002a1ab6` skips brightness while the flag `DAT_005db20e` is set. Its meaning is unknown.
- **Dead end:** `FUN_00262f68` also handles code `10`, but it is MStar's stock handler and its brightness
  call goes to `FUN_00245a3b`, an empty function.
- **Likely** the driver is the NT50510A: the default configuration word (`0x1208`) selects driver type 2,
  the queued path, and that type is where the NT50510A version check runs.

### The curves

**There are two tables. Only the panel table counts.** `FUN_002a83a3` (27GP95R) copies `f0` bytes from the table of the panel
type over the general table at every start. The list is at RAM `41f7c4` (27GP95R) / `4217c4` (27GP950) and has one
entry: panel type 5, LM270WR8-SSA1. The configuration word `0287` >> 7 = 5 selects it.

| Curve | 0% | 30% | 80% | 100% |
|---|---|---|---|---|
| 0 (default), 2 | **20** | 50 | 95 | 109 |
| 1 | 45 | 87 | 173 | 255 |
| 3, 4, 5 | 20 | 58 | 135 | 189 |

- Straight lines between the points. Each curve is four little-endian 16-bit numbers; levels are 8-bit (maximum 255).
- The panel table has 16 x 1 zones, so the multi-zone path (`FUN_002dc507` on the 27GP95R) is used.
- On the default curve, 0% is 18% of the 100% level. That is the number sent to the driver, not measured light.
- **Floor:** with 0% = 5 on the 27GP95R, brightness 0-8 (levels 5-17) look the same and 9 (level 19) is brighter.
- Settings sent to the LED driver at startup (27GP95R): RAM `421e5c`, `0c` bytes per panel type. Type 5:
  `05 04 06 02 0c 00 70 00 0f 3c`. Meaning unknown; the other types have `ff ff` instead of `0f 3c`.
- **Message type 0 to the driver is a separate 0-255 value, likely the LED current.** Confirmed on the 27GP95R: 64 instead of
  255 makes the whole range much darker, no flicker. Stock `ff` is set on every update in `FUN_002da605` (27GP95R) /
  `FUN_002da5bf` (27GP950), field `+21c`. The firmware moves to a new value one step per update
  (`FUN_002dc623`), **likely** why 1 to 0 (8 steps) fades over up to 2 seconds on the 27GP95R. Current 0 is completely dark. `FUN_002dd3ff` uses panel
  table byte `4a` (191) in one dimming case.
- `make_package.py --dim K` replaces 26 bytes there (`2da63e` / `2da5f8`): current = K + 8 x brightness, at most 255.
- With local dimming active the firmware itself can use 0 as the lowest level.
- `make_package.py --fine` uses current = brightness x brightness instead (255 from brightness 16). Starts and runs on the 27GP95R.
- **Own DDC/CI commands (added by default), on both monitors since 2026-12-24, the current version since 2026-12-25.** Command `52` is unchanged.
  - **`E1` = brightness with decimals, the monitor fades by itself.** 0 = dark, 1 to 10000 = 0.01 to 100.00, 65535 = fade back to normal brightness; anything else is
    ignored. At whole numbers exactly the slider's light, in between level and current in between (`_set_light` in `usb-update/lgmonitor/light_command.py`). Get returns the wanted value
    (65535 when off) with the maximum 10000; other firmware answers "unknown" with 65535, so this tells whether the patch runs.
  - The version number stays LG's (4.02 / 4.07). Earlier versions reported 4.08 to 4.15 and took E1 = level x current (20 to 27795, 0 = normal); `ddc.py` still knows them.
  - `E0` = both numbers at once without a fade: level x 256 + LED current, 0 = normal brightness. Get returns what is shown now, so it can be used to watch a fade.
  - Values above the SDR maximum are ignored. Zones the firmware switched off stay off. All forgotten when the power goes.
  - **Why a fade:** the backlight update runs every 20 ms and sends one number per run, level first. When both change at once, new level x old current is lit
    for 20 ms (100% -> 1% passed through 255%). The fade changes only one number per update, about 1/16 of the light per step.
  - **Which pair (the owner's idea):** from light 5100 (level x current) up the current is full (243 to 255, trimmed for values between two levels) and the level
    does the rest, like the original. Below, the level is 20 (up to 39 at very low light) and the current does the rest. So both numbers normally move in the same
    direction, one after the other, and `off` needs no detour: the firmware's own pairs lie on the same line.
  - Simulated against the first version: wrong-way movement over 5% on `off` 0.7% of cases instead of 58%; on other changes 3% instead of 0.6%, nearly all of them
    below 2% light; the same value ends on the same pair (first version: up to 30 different ones). Price: about 850 different values, steps up to 5% below 20%.
  - The code (1466 bytes, `usb-update/lgmonitor/light_command.py`) replaces an unused menu page at `2c19fa` (27GP95R) / `2c19ac` (27GP950); the 5 calls of the
    original Set, Get and "send to LED driver" functions go through it. RAM: `53e71e` and `53f564`-`53f571` / `54076e` and `5415b4`-`5415c1`, used by nothing else, cleared at every start.
  - Still unused as Set and Get codes on both models: `E3 EC ED EE F1 F2 F3 FC FD FF`.
- **The LED driver link is 8-bit.** `FUN_00242906` (27GP95R) sends only the low byte of each number, 30 bytes per packet, so a larger current
  number could not work. The driver reads message types 0/1 back as 12-bit, 16 x the byte, so it may be finer inside. Level and current should
  multiply; together they give about 11800 different light values. Calculated, not measured.
- **Likely** curves 3-5 are for HDR. **Unknown:** exactly which picture modes use curves 1-5.
- The general table (255, 400, 1511, 2308 and so on) is only a default and is never used with this panel.

### Where to patch

| Program | Panel table, curve 0 | Curve 2 | General table (no effect) |
|---|---|---|---|
| 27GP950, bank A and B | `21dedc` | `21deec` | `21e030` |
| 27GP95R | `21bedc` | `21beec` | `21c030` |

Offsets are in the unpacked `main_app.bin`. Stock bytes are `14 00` (20). The app is compressed in flash, so use
`usb-update/make_package.py` (uses `pack.js`).

## Memory map of the main program (verified)

Flash `031080` (`3800` bytes, uncompressed) loads at RAM `200000`, the unpacked app at `203800`. Data is
little-endian, instructions are big-endian. 194 string pointers match at this address; other candidates
gave 24 or fewer. The two bytes after the app's length field are not checked by the boot loader, according
to the Dough project.

## Related projects on GitHub

| Project | Why it matters |
|---|---|
| [eb4x/ghidra-plugin-aeon](https://github.com/eb4x/ghidra-plugin-aeon) | AEON R2 for Ghidra, tested against the vendor tools. Used by `bin2src` |
| [niklas389/dough_es07d03_firmware](https://github.com/niklas389/dough_es07d03_firmware) | Dough Spectrum: same MST9U4 chip **and same LM270WR8-SSA1 panel**. Firmware map, patches, assembler, emulator |
| [franc1sc0sv/monitor-firmware](https://github.com/franc1sc0sv/monitor-firmware) | Patched Samsung MST9U monitors, code-cave patches |
| [joshado/s718ql-firmware-patch](https://github.com/joshado/s718ql-firmware-patch) | Another MST9U firmware patched with Ghidra |
| [TimRots/lg-dualup-dim](https://github.com/TimRots/lg-dualup-dim) | Dims an LG 28MQ780 below 0% by lowering RGB gain over DDC/CI (Linux) |
| [xusheng6/aeon-r2-architecture](https://github.com/xusheng6/aeon-r2-architecture) | AEON R2 for Binary Ninja |

## Before flashing

- Keep the original dumps and an external programmer (such as a CH341A) ready.
- Start with a tiny text or image edit. On the 950, make it in bank B; if it shows on screen,
  resources come from there.
- Do not edit `SECU_R2`; it is followed by a 256-byte block that looks like a signature. No signature was
  seen on the main app, but that is not proven.
- Do not clone one monitor onto another. If it is ever needed, keep the target's own
  `fd0000-ffffff` on chip 1, and `0e4000`, `0fe000` and the EDIDs on chip 2. On the 950 also keep
  the extra EDID copies.
- Chip 1 and chip 2 probably need matching versions, so treat them as a pair.

## Open questions

- [ ] Were the dumps made before or after the panel swap?
- [ ] Which sensor and software made the current profiles?
- [ ] Is the colour problem an overall tint, or does it vary across the screen?
- [ ] What is the table at `fd4000` (backlight, uniformity, something else)?
- [ ] What do `Init Backlight` and `Backlight Dimming` show in the service menu?
