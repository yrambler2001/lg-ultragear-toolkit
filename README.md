# LG UltraGear toolkit (unofficial)

Tools for the LG 27GP950 and 27GP95R: brightness below the factory minimum, fine light control from a Mac, firmware dumps and rescue.
Not made or supported by LG. "UltraGear" is a trademark of LG.

> **Risk:** this changes monitor firmware. One early build stopped a monitor from starting, and it had to be opened and repaired with an RP2040.
> Everything has run on only two monitors, one of each model, with firmware 4.02 (27GP95R) and 4.07 (27GP950). There is no tested rescue for the 27GP950.

**Private files:** `fw/` (flash dumps) and the firmware packages in `usb-update/` are needed by the tools and tests, but are not in git and must
never be published. After cloning, run `git config core.hooksPath .githooks`, which refuses commits with such files.
**Before publishing:** `lgflash.py` and `make_package.py` contain the password of LG's packages. Remove it and start with a fresh history.

## LG 27GP950 / 27GP95R: brightness below the factory minimum

The original firmware never goes below a fairly bright backlight at 0%. This project patches it. Status 2026-12-24:
**installed and working on both monitors** (27GP95R reports 4.15, 27GP950 reports 4.08): 0 is dark, finer steps near 0, and light control from the Mac with fades:
`usb-update/ddc.py light 27GP950 1.5` (% of the original minimum), `off` = normal brightness.

### Quick start (over the monitor's USB cable, on a Mac)

```
cd usb-update
python3 patch.py status        # which monitor and firmware
python3 patch.py               # patch: 0 = no LED current
python3 patch.py --dim 24      # patch: 0 = about 10% of the original minimum
python3 patch.py --cmd         # installed on both: finer steps near 0 and the DDC commands for ddc.py light
python3 patch.py restore       # back to the original firmware
```

1. Connect one monitor by USB **and** video. Close BetterDisplay. Set the brightness to about 30.
2. Run `patch.py` and type the model name to confirm. It takes 8 to 12 minutes on the 27GP95R, 21 to 24 on the 27GP950.
3. Unplug the monitor's **power cable** for 10 seconds, then run `patch.py status` again.

Needs Python 3 and node, nothing else. **Risk:** if a patched firmware does not start, the monitor does not go back by itself
and is not reachable over USB. Recovery then needs the RP2040 tool below or a flash programmer, with the monitor opened.

### What the patch does

Light = level x LED current. The original always uses full current (255) and lowers only the level, which has a floor: levels
below about 17-19 all look the same. The patch keeps the levels and makes the current follow the brightness:
`current = K + 8 x brightness`, at most 255.

| Brightness | Original | `--dim 24` | `--dim 0` |
|---|---|---|---|
| 0 | 100% | about 10% | 0 |
| 5 | 124% | about 31% | about 20% |
| 10 | 150% | about 61% | about 47% |
| from 32 | same | same | same |

**Seen on the 27GP95R with `--dim 0`:** 0 is completely dark, no flicker. Going from 1 to 0 fades out over up to 2 seconds.

Percent of the original minimum, calculated, not measured. It is 26 bytes of code and the version number.

### Folders

| Path | Contents |
|---|---|
| `usb-update/` | the patcher, flashing over USB, ready packages, tests, logs. See its `README.md` |
| `pico-flasher/` | RP2040 firmware and tool for reading, writing and rescuing through the flash chip. See its `README.md` |
| `NOTES.md` | everything learned about the firmware: memory map, brightness code, banks, protocols |
| `unpack.js`, `pack.js` | take a flash dump apart and put it together again |
| `bin2src/`, `src/` | turn a dump into assembly and C-like code, and the result |
| `fw/` | original dumps. **Keep them safe** |

**Private:** `fw/`, `unpacked/`, `packed/`, `src/` and `pico-flasher/*after_failure*.bin` contain serial numbers and probably
HDCP keys. The firmware packages are LG's copyrighted code. Do not publish any of them.
