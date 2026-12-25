# LG UltraGear toolkit (unofficial)

Tools for the LG **27GP950** and **27GP95R**: a backlight that goes far below the factory minimum, fine light control from a Mac,
firmware dumps and rescue. Not made or supported by LG. "UltraGear" is a trademark of LG.

> **Risk:** this changes monitor firmware. One early build stopped a monitor from starting, and it had to be opened and repaired with an RP2040.
> A monitor whose patched firmware does not start does **not** go back by itself and cannot be reached over USB.
> Everything has run on only two monitors, one of each model, with firmware 4.02 (27GP95R) and 4.07 (27GP950). The rescue tool supports only the 27GP95R.

## What you get

- **The backlight can be switched off completely.** Brightness 0 means *no light*. In the original firmware, 0 is still fairly bright.
- **Fine steps just above 0,** where the original has none.
- **Precise light control from the Mac** over the normal video cable: the brightness scale with decimals, such as 2.1 or 2.3, and a smooth fade.
- **The original firmware stays** in the monitor's second memory bank, so you can go back.

| | 27GP95R | 27GP950 |
|---|---|---|
| Original firmware | 4.02 | 4.07 |
| Version shown with the patch | 4.02, as original | 4.07, as original |
| On the author's monitors | works | works |
| Time to write over USB | 8 to 12 minutes | 21 to 33 minutes |
| Rescue with an RP2040 | worked | not supported yet |

The patch keeps LG's version number. `patch.py status` asks the monitor itself whether it is patched.

## Install the patch

Needs an Apple Silicon Mac, Python 3 and node. Connect one monitor by USB **and** video, close BetterDisplay and LG OnScreen Control, keep the Mac on power.

**1. Check the firmware version**

```
cd usb-update
python3 patch.py status        # changes nothing
```

The patch is made for exactly **4.02 (27GP95R)** and **4.07 (27GP950)**. For any other version the patch must be updated first; `patch.py` refuses it.

**2. Dump the firmware of your monitor over USB.** The patch is built from it, LG's firmware is not in this repository.

```
python3 dump_usb.py 27GP95R ../fw/27gp95r.bin      # about 1.5 hours
python3 dump_usb.py 27GP950 ../fw/27gp950.bin      # about 4 to 5 hours
```

Use these file names, `patch.py` looks for them. Changes nothing in the monitor's flash. Afterwards unplug the monitor's **power cable** for 10 seconds.
Keep the dump: it is your backup, and private. *`dump_usb.py` has so far run only in simulation; the times are estimates.*

**3. Patch**

```
python3 patch.py
```

Type the model name to confirm. Do not touch the monitor or its cables until it is done. Then unplug the **power cable** for 10 seconds again
(the power button is not enough). `patch.py status` must now say "patched".

This installs the finer brightness and the additional DDC command that `ddc.py precise` needs. To leave that command out:
`python3 patch.py --no-additional-precise-ddc-command`

### What the patch changes

Two numbers inside the monitor make the light: **light = level x current**.

- **Level** (20 to 109) is what LG changes with the brightness setting. Below 20 it has no more effect.
- **Current** (0 to 255) is always full in the original firmware. The patch lowers it at the dark end, down to 0.

| Brightness setting | Original: level x current | Patched: level x current | |
|---|---|---|---|
| **0** | 20 x 255 | 20 x **0** | **no light** |
| **1** | 21 x 255 | 21 x **1** | the darkest light the LEDs can do |
| 2 | 22 x 255 | 22 x **4** | |
| 3 | 23 x 255 | 23 x **9** | |
| 5 | 25 x 255 | 25 x **25** | |
| 10 | 30 x 255 | 30 x **100** | |
| **15** | 35 x 255 | 35 x **225** | last setting that differs |
| **16** | 36 x 255 | 36 x 255 | from here on the same as the original |
| 30 | 50 x 255 | 50 x 255 | |
| 50 | 68 x 255 | 68 x 255 | |
| **100** | 109 x 255 | 109 x 255 | brightest, the same as the original |

The original at 0 (20 x 255 = 5100) is about as bright as the patched firmware at 12.5.

**Go back:** `python3 patch.py restore`, then unplug the power for 10 seconds. The step it uses has worked on the 27GP95R; on the 27GP950 only in simulation.
Do not let LG's OnScreen Control update the firmware: that could replace the patch.

## Set the light from the Mac

Over the video cable, no USB needed. Several monitors can be connected, also of the same model: the `1` below is the monitor's **number**.

```
cd usb-update
python3 ddc.py                   # list the monitors: number, firmware, present values

python3 ddc.py precise 1 2.1     # very dim
python3 ddc.py precise 1 2.3     # a little brighter
python3 ddc.py precise 1 30      # normal use
python3 ddc.py precise 1 0       # no light at all
python3 ddc.py precise 1 off     # back to the monitor's own brightness

python3 ddc.py rough 1 30        # the monitor's own brightness, whole numbers only
```

The list looks like this:

```
1: 27GP950, firmware 4.07, bank B
   rough    13
   precise  off
2: 27GP95R, firmware 4.02, bank B
   rough    9
   precise  2.30, level 24, current 5
```

The number is the display output of the Mac, so a monitor should keep it while it is connected, even if you unplug another one. After reconnecting it or restarting the Mac, look at the list again.
With two of the same model, set one of them to 0 to see which one it is.

### Rough and precise

Both use the same scale from 0 to 100, and at whole numbers both give the same light (in the normal picture modes).

| | `rough` | `precise` |
|---|---|---|
| What it is | the monitor's own setting, the slider in its menu. BetterDisplay changes the same one | an additional command of this patch that sets the light directly |
| Values | whole numbers only: 0, 1, 2 ... 100. **No decimals** | 0 to 100 **with decimals**: 2.1, 2.3, 30.5 |
| Fade | the monitor's own | smooth, usually about a second |
| After a power cut | kept | forgotten, the monitor uses its own brightness again |
| Without the patch | works | does not work |

- **`precise` wins while it is active.** The slider and `rough` then have no visible effect until `precise 1 off`.
- How fine it is: about 25 to 40 steps between two whole numbers up to 16, then about 7, and 2 to 4 above 30.
- From very low light the first steps up are visible. Everything between 0 and 1 is the darkest light the LEDs can do.

What the monitor sets for some `precise` values, with the edge cases:

| `precise` | Level x current | |
|---|---|---|
| **0** | 20 x 0 | no light |
| **0.01 to 0.99** | 20 x 1 | all the same: the darkest light |
| 1 | 21 x 1 | |
| 2.1 | 24 x 4 | |
| 2.3 | 24 x 5 | |
| 10 | 20 x 150 | the same light as `rough 10` (30 x 100) |
| 10.5 | 20 x 168 | |
| **12.5** | 20 x 253 | up to here mainly the current changes, above it the level |
| 16 | 36 x 255 | |
| 30.5 | 51 x 253 | |
| **100** | 109 x 255 | brightest |
| below 0, above 100 | | refused, nothing changes |
| **off** | | back to the monitor's own brightness |

Below 5 the pair can differ a little depending on where the fade started; the light is the same within 2%.

### Turn the light off

**0 is no light at all**, not just dim. All three ways work:

- brightness 0 in the monitor's menu
- `python3 ddc.py rough 1 0`
- `python3 ddc.py precise 1 0`

The monitor keeps running and the Mac still sees it, but the screen is black, and so is **the monitor's own menu**. To get the light back, set a higher value
the same way. After `precise 0`, use `precise 1 off` or any other value; cutting the monitor's power also ends it.

`off` does **not** mean light off. It switches the precise control off and returns to the monitor's own brightness.

`ddc.py pair 1 LEVEL CURRENT` sets the two raw numbers behind the light directly, without a fade, for experiments.

For your own programs: DDC/CI command `E1` = brightness x 100 (1050 = 10.5; 0 = dark, 10000 = maximum, 65535 = off), `E0` = level x 256 + LED current. A Get of `E1` with the maximum 10000 means the patch is there.

## Dump the firmware over USB

```
python3 dump_usb.py 27GP950 ../fw/27gp950_new.bin      # another dump: about 2.5 hours, 27GP95R 50 minutes
python3 dump_usb.py check ../fw/27gp950_new.bin        # check a dump, no monitor needed
```

Read-only. Saves every 64 KB and continues after a stop with the same command. Afterwards unplug the power cable for 10 seconds.
Tested on a simulated monitor with faults, **not yet on a real one**.

## If the monitor does not start

- **27GP95R:** open it, connect an RP2040 to the flash chip and select the original firmware, see [`pico-flasher/`](pico-flasher/README.md). This has worked.
- **27GP950:** the same should work, but `picoflash.py` does not support it yet. Keep the dump safe; a flash programmer can write it back.

## How the patch works

Light = backlight level x LED current. The original always uses full current (255) and lowers only the level, and below about 17-19 the level has no
effect. `ddc.py precise` does the same as long as the original could reach that light; for less light the level stays at its minimum (20 to 40) and only the current goes down. The patch also lowers the current: brightness x brightness, at most 255, so 0 at brightness 0. That part is 26 bytes of code.
About 1.5 KB more is for the additional DDC commands and the fade, in place of an unused menu page.

The new firmware goes into the spare bank B. Every block is read back and compared, and only then is bank B selected.
More in [`usb-update/README.md`](usb-update/README.md) and [`NOTES.md`](NOTES.md).

## What is in a dump

A dump is a complete copy of a memory chip. Each monitor has two:

| Chip | Size | Dump | Job |
|---|---|---|---|
| **1: scaler** | 16 MB | `fw/27gp950 1.bin` | the monitor itself: picture, menu, brightness, settings. **The patch changes only this one**, and `dump_usb.py` reads it |
| **2: video input** | 2 MB | `fw/27gp950 2.bin` | HDMI, DisplayPort and copy protection (HDCP). Never changed; read with a programmer |

### Chip 1, from start to end

| Address | What is there | Changed by the patch |
|---|---|---|
| `000000` | first code after power-on, standby controller, boot loader | no |
| `010000` | **bank A:** the boot byte, which selects bank A or B, then the main program (compressed) | only the boot byte |
| `1b0000` | 27GP95R: HDCP program, then the menu's pictures, fonts and texts. 27GP950: a copy of chip 2's firmware and leftovers of an update | no |
| `800000` | **bank B:** place for a second main program, empty on a new 27GP95R. **The patched firmware goes here** | yes |
| `9a0000` | 27GP950: HDCP program, pictures, fonts and texts of bank B, used by both banks | no |
| `fd0000` | a table with unknown purpose. From here on the data belongs to this one monitor | no |
| `ff0000` | colour calibration | no |
| `ffc000` | settings and **serial number**, with a backup at `fff000` | no, the monitor writes them |
| `ffe000` | secure store, probably **HDCP keys** | no |

### Unpack it

```
node unpack.js "fw/27gp950 1.bin"      # into unpacked/, takes a second
node pack.js                           # put it together again, into packed/
```

| In `unpacked/27gp950_1_scaler/` | What it is |
|---|---|
| `bank_a/`, `bank_b/` | the two firmware banks. The 27GP95R has no such folders, its files are directly in `27gp95r_1_scaler/` |
| `.../main_app/main_app.bin` | **the main program**, unpacked, 3.4 MB: all functions of the monitor, the brightness table and LG's menu texts in many languages |
| `.../main_app/strings.txt` | readable messages found in it, useful for finding your way around |
| `.../main_app/edid/` | templates of the EDIDs: what the monitor tells the computer about its resolutions and refresh rates |
| `.../resources/0134_...` to `0197_...` | 16 fonts of the menu: `glyphs.png` with all characters, `font.json` says which is which |
| `.../resources/0819_...`, `081b_...` | 240 small pictures: menu icons, frames and the steps of the menu's animations, plus a few MStar demo pictures |
| `.../resources/081a_...` | the UltraGear logo animation, 18 pictures |
| `.../resources/081c_...` | a turning circle, 15 pictures |
| `.../resources/0827_...` | `texts.json`: an English and Chinese sample menu of the chip maker MStar, apparently unused by LG |
| `regions/` | every used part of the chip as raw bytes, named by address and purpose |
| `edid/`, `info.json` | EDIDs found elsewhere on the chip, and what the unpacker found out |

Chip 2 gives `edid/` (the EDIDs that DisplayPort and HDMI really use), `regions/` and `strings.txt`.

**Changing something:** replace a PNG by one of the same size, or edit a file, then run `pack.js`. It writes only what differs and corrects the checksums. The rules are
in [`NOTES.md`](NOTES.md). It works only with the original dumps it knows. Unpacking again overwrites your changes. `patch.py` does all this by itself.

To read the program as code instead of bytes, use [`bin2src/`](bin2src/README.md).

## Folders

| Path | Contents |
|---|---|
| [`usb-update/`](usb-update/README.md) | everything above. Its README has the details: low-level tools, packages, banks, USB protocol, what went wrong |
| [`pico-flasher/`](pico-flasher/README.md) | read, write and rescue through the flash chip with an RP2040 |
| [`NOTES.md`](NOTES.md) | everything learned about the firmware: memory map, brightness code, protocols |
| `unpack.js`, `pack.js`, `flashlib/` | take a flash dump apart and put it together again |
| [`bin2src/`](bin2src/README.md) | turn a dump into assembly and C-like code |

**Tests** never touch a monitor: `python3 usb-update/run_tests.py`, about 30 seconds. Most of them need the private dumps of both monitors and are skipped without them.
Code style: `uvx ruff check` and `uvx ruff format`, with the settings in `ruff.toml`; JavaScript: `npx prettier@3`.

## Private files

Dumps (`fw/`), unpacked or decompiled firmware, packages and logs are not in git and must never be published: they contain serial numbers,
probably HDCP keys, and LG's copyrighted code. After cloning, run `git config core.hooksPath .githooks`, which refuses commits with such files.

## License

[MIT](LICENSE), for the tools and notes in this repository. LG's firmware is not part of it and stays LG's.
