# Flash access through an RP2040

Reads and writes the monitor's 16 MB flash chip (GD25Q128, ID `c84018`, 3.3 V) while it is on the board. Used to recover the 27GP95R and to write its
patched firmware. The monitor must be open. `boot-a` and `flash` support **only the 27GP95R**. To patch a working monitor without opening it, use USB: see
the [main README](../README.md).

| Flash pin | Signal | RP2040 |
|---|---|---|
| 1 | CS | GP17 |
| 2 | Data out | GP16 |
| 3 | WP | GP20 (internal pull-up) |
| 4 | Ground | GND |
| 5 | Data in | GP19 |
| 6 | Clock | GP18 |
| 7 | HOLD | GP21 (internal pull-up) |
| 8 | 3.3 V | from the monitor, which stays plugged in. Do not connect it to the RP2040 |

## Setting up a new RP2040
1. Download MicroPython for the RP2040 from [micropython.org](https://micropython.org/download/RPI_PICO/) (used here: v1.29.0; the file is not in git).
2. Hold BOOTSEL while plugging the board in, then `picotool load -v -x RPI_PICO-20260824-v1.29.0.uf2` (or copy the file to `RPI-RP2`).
3. `python3 picoflash.py install` copies `pf.py` and `main.py`. Install again after every change to them.

| File | Use |
|---|---|
| `pf.py`, `main.py` | our program on the RP2040. All pins are disconnected unless a command runs |
| `picoflash.py` | the command on the Mac. Without arguments it lists everything |

## Rescue: the monitor does not start
Monitor plugged in, wires connected: `python3 picoflash.py boot-a --yes-write --hz 4000000`, then unplug the monitor for 10 s.
It checks that bank A is the original 27GP95R firmware and only changes the boot byte.

## Writing a package (27GP95R only)
**While the monitor runs, its CPU reads the flash all the time. Never write then.** `flash` gets around that by holding the chip's
HOLD pin low during power-up, so the CPU finds no program and gets stuck:
1. Unplug the monitor's power. Run `python3 picoflash.py flash ../usb-update/PACKAGE.zip --yes-write --hz 4000000`.
2. When it says so, plug the power in and wait 10 s. The monitor looks dead; that is intended.
3. In another terminal, in this folder: `touch go`. It writes only if the lines are quiet for 5 s, checks both banks, and
   selects bank B last. Then unplug the monitor for 10 s.

Took about a minute with 2 changed blocks, a few minutes for a complete new firmware.

## Findings
- Drive strength: 2 mA is too weak, because the stuck CPU holds CS and CLK low. 8 mA works.
- Reads at 1, 2, 4 and 8 MHz with about 20 cm wires were identical. The whole chip takes 66 s at 4 MHz.
- Status `8c` = `f00000-ffffff` write-protected by the monitor's firmware. Fine: nothing is written there.
- Keep the RP2040 powered while its wires are on the monitor.
- `write` (a whole 16 MB file) has not been used on the monitor yet. `boot-a`, `flash` and `read` have.
