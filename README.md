# LG UltraGear toolkit (unofficial)

Tools for the LG **27GP950** and **27GP95R**: a backlight that goes far below the factory minimum, fine light control from a Mac,
firmware dumps and rescue. Not made or supported by LG. "UltraGear" is a trademark of LG.

> **Risk:** this changes monitor firmware. One early build stopped a monitor from starting, and it had to be opened and repaired with an RP2040.
> A monitor whose patched firmware does not start does **not** go back by itself and cannot be reached over USB.
> Everything has run on only two monitors, one of each model, with firmware 4.02 (27GP95R) and 4.07 (27GP950). The rescue tool supports only the 27GP95R.

## What you get

- **Brightness 0 is completely dark** instead of fairly bright, with finer steps just above it.
- **Light control from the Mac** over the normal video cable: like the brightness slider, but with decimals and a smooth fade. About 850 different values instead of 101.
- **The original firmware stays** in the monitor's second memory bank, so you can go back.

| | 27GP95R | 27GP950 |
|---|---|---|
| Original firmware | 4.02 | 4.07 |
| Installed now (`--cmd`), works | 4.14 (current version) | 4.08 (first version) |
| Current version of the patch | 4.14 | 4.11 |
| Time to write over USB | 8 to 12 minutes | 21 to 24 minutes |
| Rescue with an RP2040 | worked | not supported yet |

The numbers differ only because the tools tell the models apart by version. The first version (4.15 / 4.08) picks level and current differently and has a slight ripple on `off`; `ddc.py` works with both.

## Install the patch

Needs an Apple Silicon Mac, Python 3 and node. The packages must be in `usb-update/` (see *Private files*).

```
cd usb-update
python3 patch.py status        # which monitor and firmware, changes nothing
python3 patch.py --cmd         # install
```

1. Connect one monitor by USB **and** video. Close BetterDisplay and LG OnScreen Control, keep the Mac on power.
2. Run the command and type the model name to confirm. Do not touch the monitor or its cables until it is done.
3. Unplug the monitor's **power cable** for 10 seconds (the power button is not enough). `patch.py status` must then show the new version.

| Command | Brightness in the monitor's menu | Light control from the Mac |
|---|---|---|
| `patch.py --cmd` (**recommended**) | 0 is dark, fine steps near 0 | yes |
| `patch.py --fine` | the same | no |
| `patch.py` | 0 is dark, coarser steps near 0 | no |

Light compared with the original minimum (calculated, not measured):

| Brightness | 0 | 1 | 2 | 3 | 5 | 10 | 16 | 32 and up |
|---|---|---|---|---|---|---|---|---|
| Original | 100% | 105% | 110% | 115% | 125% | 150% | 180% | 260% and up |
| `--cmd`, `--fine` | 0 | 0.4% | 1.7% | 4% | 12% | 59% | as original | as original |
| `patch.py` | 0 | 3% | 7% | 11% | 20% | 47% | 90% | as original |

**Go back:** `python3 patch.py restore`, then unplug the power for 10 seconds. The step it uses has worked on the 27GP95R; on the 27GP950 only in simulation.
Do not let LG's OnScreen Control update the firmware: that could replace the patch.

## Control the light from the Mac

Over the video cable, no USB needed. Works with both monitors connected.

```
python3 ddc.py                       # all monitors: version, brightness, own light value
python3 ddc.py light 27GP950 10.5    # like the brightness slider, 0 (dark) to 100, but decimals work too
python3 ddc.py light 27GP950 off     # back to the brightness of the monitor's menu
```

- `light 10` gives the same light as brightness 10 in the normal picture modes. In between there are about 25 steps per slider step up to 16, then 7, and 2 to 4 above 30.
- The monitor fades by itself, usually in about a second. A new value during a fade is fine.
- `light 0` also makes the monitor's menu dark. `off`, any other light value or cutting the power brings the picture back.
- While a light value is active, the menu's and BetterDisplay's brightness have no effect. It is forgotten when the monitor loses power.
- From very low light the first steps up are visible, because the LED current can only be 1, 2, 3 and so on there. Everything between 0 and 1 is the darkest light.
- `ddc.py pair MODEL LEVEL CURRENT` sets the two raw numbers directly, without a fade.

For your own programs: DDC/CI command `E1` = light (5100 = original minimum, at most 27795, 1 to 19 = dark, 0 = off; the first version has no dark), `E0` = level x 256 + LED current; current 0 is dark.

## Dump the firmware over USB

```
python3 dump_usb.py 27GP950 ../fw/27gp950_new.bin      # about 2.5 hours, 27GP95R about 50 minutes
python3 dump_usb.py check ../fw/27gp950_new.bin        # check a dump, no monitor needed
```

Read-only. Saves every 64 KB and continues after a stop with the same command. Afterwards unplug the power cable for 10 seconds.
Tested on a simulated monitor with faults, **not yet on a real one**.

## If the monitor does not start

- **27GP95R:** open it, connect an RP2040 to the flash chip and select the original firmware, see [`pico-flasher/`](pico-flasher/README.md). This has worked.
- **27GP950:** the same should work, but `picoflash.py` does not support it yet. Keep the dump safe; a flash programmer can write it back.

## How the patch works

Light = backlight level x LED current. The original always uses full current (255) and lowers only the level, and below about 17-19 the level has no
effect. `ddc.py light` does the same from 100% up; below that the level stays at its minimum (20 to 40) and only the current goes down. The patch also lowers the current: brightness x brightness with `--cmd` and `--fine`, 8 x brightness otherwise, at most 255.
That part is 26 bytes of code. `--cmd` adds about 1 KB for the two DDC commands and the fade, in place of an unused menu page.

The new firmware goes into the spare bank B. Every block is read back and compared, and only then is bank B selected.
More in [`usb-update/README.md`](usb-update/README.md) and [`NOTES.md`](NOTES.md).

## Folders

| Path | Contents |
|---|---|
| [`usb-update/`](usb-update/README.md) | everything above. Its README has the details: low-level tools, packages, banks, USB protocol, what went wrong |
| [`pico-flasher/`](pico-flasher/README.md) | read, write and rescue through the flash chip with an RP2040 |
| [`NOTES.md`](NOTES.md) | everything learned about the firmware: memory map, brightness code, protocols |
| `unpack.js`, `pack.js` | take a flash dump apart and put it together again |
| [`bin2src/`](bin2src/README.md) | turn a dump into assembly and C-like code |

**Tests** never touch a monitor, but need the private dumps and packages: `test_lgflash.py`, `test_patch.py`, `test_dump.py` and `test_ddc.py` in `usb-update/`.
Run them after every change to the tools.

## Private files

Dumps (`fw/`), unpacked or decompiled firmware, packages and logs are not in git and must never be published: they contain serial numbers,
probably HDCP keys, and LG's copyrighted code. After cloning, run `git config core.hooksPath .githooks`, which refuses commits with such files.
