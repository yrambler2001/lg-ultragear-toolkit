# USB patcher: technical details

How to install the patch, control the light and make a dump is in the [main README](../README.md). This file has the rest.

## State (2026-12-24)
- **27GP95R:** `..SV4.02..MIN20_FADE0` in bank B, original 4.02 in bank A. Written through the RP2040 (`../pico-flasher`), because an earlier build had
  stopped the monitor from starting. Fades checked by the owner and over the video cable.
- **27GP950:** `..SV4.07..MIN20_FADE0` in bank B, original 4.07 in bank A. Written over USB with the code of `patch.py` (48 to 65 seconds per block). Fades
  checked over the video cable.
- Not used on a real monitor yet: `patch.py restore` (its `switch-old` step worked on the 27GP95R), `dump_usb.py`.

## What went wrong on the way
| Build | Result | Reason |
|---|---|---|
| MIN128, FLATTEST | no effect | changed the general table, which is overwritten by the panel's table at every start |
| MIN5 | 0-8 all the same | the level has a floor at about 17-19 |
| MIN5_CUR64 | much darker everywhere, no flicker | LED current 64 instead of 255: this is the way below the floor |
| first MIN20_DIM0 | **monitor did not start** | `pack.js` put the unpacked size one byte off; the boot loader reads it at `end - 6`. Fixed |

The tools now refuse images the boot loader could not unpack. Files named `DONOTUSE_...` in `obsolete/` would not start.

## Low-level tools
| File | Use |
|---|---|
| `lgflash.py` | `info`, `read`, `plan`, `write`, `rewrite`, `switch-old` over USB, without questions. For troubleshooting |
| `make_package.py` | makes the packages, offline, needs node: `make_package.py 27GP95R --level 20 --dim 0 --fine` |
| `read_test.py` | quick read-only flash test against the dump |
| `rescue.py` | waits for a monitor that no longer starts to show up on USB and selects bank A. Did not help when it was needed: the monitor never appeared |
| `lgmonitor/` | the code behind the scripts. Start with `models.py` (everything that depends on the model and firmware version) and `light_command.py` (the added machine code) |
| `run_tests.py`, `tests/` | tests on simulated monitors, never touch a real one. They run the real machine code of the patch |

## Packages
| File | Monitor | Contents |
|---|---|---|
| `..27GP95R_SV4.02..MIN20_FADE0` | 27GP95R | what `patch.py` installs. **Installed** |
| `..27GP950_SV4.07..MIN20_FADE0` | 27GP950 | what `patch.py` installs. **Installed** |
| `..MIN20_FINE0` | both | with `--no-additional-precise-ddc-command`. Not tested in this form |
| `..27GP95R_SV4.01..STOCK402` | 27GP95R | original 4.02 from the dump. Optional: without it the patcher uses the dump in `fw/` |
| `..27GP950_SV4.06..STOCK407` | 27GP950 | LG's original 4.07. Optional: without it the patcher uses the dump in `fw/` |
| `obsolete/` | both | earlier tests. Do not install |

- **Never use a file on the other model.** `lgflash.py` refuses it.
- The packages of `patch.py` keep LG's version number, in the monitor and in the file name. `make_package.py --version` can still set another one for tests
  (4.08-4.11 for the 27GP950, 4.12-4.15 for the 27GP95R).
- LG's server has only the 27GP950: `https://lmu.lge.com/ExternalService/onscreencontrol/fw/27GP950_DSC/`
- LG's OnScreen Control should also accept these files ("Open", one monitor connected). Not tested. The 27GP95R ones have
  no NXP file, so it may report an error at the end.

## Procedure with `lgflash.py`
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
- `info` reads the boot byte, so it shows which bank is *selected*. `patch.py status` also asks for the light command, which proves that the patch runs.
- Highest and lowest level must differ: the firmware divides by the difference. The tools enforce rising values.

## Protocol (from LG OnScreen Control 7.39 for Mac; flash part confirmed on the 27GP95R)
- USB HID `043e:9a39` (27GP95R) or `043e:9a8a` (27GP950; use the interface with usage page `ff00`, not `ff01`), 64-byte reports: `08, id, session, 3=write/4=read, u32le(len | options<<16 | addr<<24), data`.
  Reply: `len+4, id, session, status, data`.
- I2C `37` = DDC/CI, `49` = flash mode, `59` = scaler debug, `5b` = video chip debug.
- Both models need the video chip bypass (`bypass()`) before flash mode. Errors on its check reads are normal.
- DDC Get: `C9` version, `CF` resource version, `FB` spare bank, `50` spare resources, `10` brightness, `15` picture mode.
- Flash chip in the 27GP95R: `c84018`. Measured read speed 6.5-7 KB/s.
