# Changing the minimum backlight of the LG 27GP950 / 27GP95R over USB

## Where we are (2026-12-24)
- **27GP95R: now runs `..SV4.15_DV39_MIN20_FADE0.zip`** from bank B (fades tested over the video cable). Before that `..SV4.12_DV39_MIN20_DIM0.zip`; the owner confirms it works: 0 is
  completely dark, no flicker, 1 to 0 fades over up to 2 seconds. The original 4.02 is in bank A.
  It was written through the RP2040 (`../pico-flasher`), because an earlier build had stopped the monitor from starting.
- **27GP950: runs `..SV4.08_DV51_NV6.07_MIN20_FADE0.zip`** from bank B, written over USB with the code of `patch.py --cmd` (21 minutes, 48 seconds per block).
  Starts, fades tested over the video cable. The original 4.07 is in bank A.
- `patch.py restore` has not been needed on a real 27GP950 yet, and `../pico-flasher` supports only the 27GP95R.

### What went wrong on the way
| Build | Result | Reason |
|---|---|---|
| MIN128, FLATTEST | no effect | changed the general table, which is overwritten by the panel's table at every start |
| MIN5 | 0-8 all the same | the level has a floor at about 17-19 |
| MIN5_CUR64 | much darker everywhere, no flicker | LED current 64 instead of 255: this is the way below the floor |
| first MIN20_DIM0 | **monitor did not start** | `pack.js` put the unpacked size one byte off; the boot loader reads it at `end - 6`. Fixed |

`lgflash.py` now refuses images the boot loader could not unpack. Files named `DONOTUSE_...` in `obsolete/` would not start.

## Tools (Python 3 on an Apple Silicon Mac, no extra packages)
| File | Use |
|---|---|
| `patch.py` | **Start here.** Guided patch and restore: `status`, `patch`, `--dim K`, `restore`, `build MODEL` |
| `make_package.py` | **Makes the brightness patch.** `make_package.py 27GP95R --level 20 --dim 24 --version 4.12`. Needs node. Offline |
| `lgflash.py` | `info`, `read`, `plan`, `write`, `rewrite`, `switch-old` over the monitor's USB cable |
| `ddc.py` | versions and brightness of all monitors over the video cable; `ddc.py brightness 27GP95R 0` |
| `patch.py --fine`, `--cmd` | `--fine`: finer steps near 0. `--cmd`: also adds the DDC commands `E1` (light, fades by itself: `ddc.py light 27GP95R 1.5` / `off`) and `E0` (`ddc.py pair`) |
| `dump_usb.py` | full 16 MB dump over USB, about 2.5 hours for the 27GP950: `dump_usb.py 27GP950 ../fw/27gp950_new.bin` (or 27GP95R, about 50 minutes). Saves as it goes and continues after a stop. `test_dump.py` tests it on a simulated monitor with faults. **Not run on a real monitor yet** |
| `read_test.py` | read-only flash test against the dump |
| `test_patch.py` | the same for `patch.py` |
| `rescue.py` | waits for a monitor that no longer starts to show up on USB and selects bank A. Did not help when it was needed: the monitor never appeared |
| `test_lgflash.py` | tests `lgflash.py` on a simulated monitor, never opens USB. Run it after every change |

`switch-old` works on the 27GP95R. `ddc.py brightness` has not been used on a real monitor yet.

## Packages
| File | Monitor | Contents |
|---|---|---|
| `..27GP95R_SV4.12..MIN20_DIM0` | 27GP95R | `--dim 0`. Worked, replaced |
| `..27GP95R_SV4.15..MIN20_FADE0` | 27GP95R | `--cmd`. **Installed** |
| `..27GP950_SV4.08..MIN20_FADE0` | 27GP950 | `--cmd`. **Installed**, written over USB in 21 minutes |
| `..27GP95R_SV4.13..MIN20_DIM24` | 27GP95R | `--dim 24` |
| `..27GP950_SV4.10..MIN20_DIM0` | 27GP950 | `--dim 0` |
| `..27GP950_SV4.09..MIN20_DIM24` | 27GP950 | `--dim 24` |
| `..27GP95R_SV4.01..STOCK402` | 27GP95R | original 4.02 from the dump. The patcher needs it |
| `..27GP950_SV4.06..STOCK407` | 27GP950 | LG's original 4.07. The patcher needs it |
| `obsolete/` | both | earlier tests. Do not install |

- **Never use a file on the other model.** `lgflash.py` refuses it.
- The version in a file name is only a label for LG's app, which refuses the installed version. The monitor reports a new
  version only if the package was built with `--version` (4.08-4.11 for the 27GP950, 4.12-4.15 for the 27GP95R).
- LG's server has only the 27GP950: `https://lmu.lge.com/ExternalService/onscreencontrol/fw/27GP950_DSC/`
- LG's OnScreen Control should also accept these files ("Open", one monitor connected). Not tested. The 27GP95R ones have
  no NXP file, so it may report an error at the end.

## Procedure
1. USB and video cable connected, BetterDisplay closed, Mac on power, use the Mac's own screen.
2. `info`, then `plan PACKAGE.zip`, then `write PACKAGE.zip --yes-write`. Do not touch the monitor or cables.
3. Unplug the monitor's **power cable** for 10 s after every `read`, `write`, `switch-old` or failed attempt. The power
   button is not enough. Garbled DDC answers mean it is needed.

## Banks and safety
| | Bank A | Bank B |
|---|---|---|
| Program | `010000-1b0000` | `800000-9a0000` |
| Resources | from `1b0000` | from `9a0000` |

Boot byte at `010000`: low digit = program bank (0 = A, 1 = B), high digit = resource bank.

- Writing only the changed blocks would save little: after one small change 21-25 of the 26 blocks differ, because the
  program is compressed.
- `write` only writes bank B, only while bank A is active, verifies every block, and changes the boot byte last.
- To rewrite bank B while it is running: `rewrite` (used once on the 27GP95R, worked), or `switch-old`, power cycle, then `write`. This avoids writing bank A, which holds the original program
  and the boot byte itself.
- **The monitor does not fall back to bank A by itself if bank B does not start** (happened on 2026-12-24).
- The boot loader was not seen to switch banks by itself. If a new program starts but misbehaves, try `switch-old`; else
  use the programmer and the dump in `../fw`.
- `info` reads the boot byte, so it shows which bank is *selected*. Only a changed version proves which program runs.
- Highest and lowest level must differ: the firmware divides by the difference. The tools enforce rising values.

## Protocol (from LG OnScreen Control 7.39 for Mac; flash part confirmed on the 27GP95R)
- USB HID `043e:9a39` (27GP95R) or `043e:9a8a` (27GP950; use the interface with usage page `ff00`, not `ff01`), 64-byte reports: `08, id, session, 3=write/4=read, u32le(len | options<<16 | addr<<24), data`.
  Reply: `len+4, id, session, status, data`.
- I2C `37` = DDC/CI, `49` = flash mode, `59` = scaler debug, `5b` = video chip debug.
- Both models need the video chip bypass (`bypass()`) before flash mode. Errors on its check reads are normal.
- DDC Get: `C9` version, `CF` resource version, `FB` spare bank, `50` spare resources, `10` brightness, `15` picture mode.
- Flash chip in the 27GP95R: `c84018`. Measured read speed 6.5-7 KB/s.
