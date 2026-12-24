# bin2src

**The output is LG's copyrighted code: keep it private.** It goes to `src/`, which git ignores.

Turns a flash dump of the LG 27GP950 / 27GP95R into assembly and C-like pseudocode.

```
bash bin2src/bin2src.sh "fw/27gp950 1.bin"         # -> src/27gp950_1/<part>.{asm,lst,c,functions.tsv}
bash bin2src/bin2src.sh -l "fw/27gp950 1.bin"      # list the programs in the dump
bash bin2src/bin2src.sh -p bank_a_main "fw/27gp950 1.bin"
bash bin2src/bin2src.sh -k "fw/27gp950 1.bin"      # also keep the Ghidra projects
```

| File | Contents |
|---|---|
| `.c` | Ghidra pseudocode. For reading; it does not compile back |
| `.asm` | Assembly with labels and data. There is no assembler for it here |
| `.lst` | The same with addresses and bytes. Reproduces the original program byte for byte |
| `.functions.tsv` | Address, size, name, number of callers/callees, strings used |

## Programs

| Part | CPU | Load address | What |
|---|---|---|---|
| chip 1 `pm_boot_8051` | 8051 | `0` | first code after power-on |
| chip 1 `boot_stage1`, `boot_stage2` | AEON R2 | `0`, `0x1000100` | boot loader |
| chip 1 `main` | AEON R2 | `0x200000` | the monitor application (menus, picture, DDC/CI...) |
| chip 1 `pm51` | 8051 | `0` | standby controller |
| chip 1 `mcu2_8051` | 8051 | `0` | second 8051 program, role unknown |
| chip 1 `secu_r2` | AEON R2 | `0xa00000` | HDCP processor |
| chip 2 `main` | AEON R2 | `0` | video input controller |
| chip 2 `secu_r2`, `boot` | AEON R2 | `0xffc00000` | HDCP processor, boot code |

On the 27GP950, chip 1 parts are prefixed with `bank_a_` / `bank_b_`. Bank A has no `secu_r2`.

## Naming functions

Create `symbols/<dump>/<part>.tsv` (see `symbols/27gp950_1/bank_a_main.tsv`) and run that part again.
Names that start with `auto_` come from texts the function prints. Everything else is `FUN_<address>`.

## How it works

`parts.js` cuts the dump into programs and finds the load addresses. `ghidra_scripts/` sets up the memory
map, completes function discovery and writes the files. The AEON R2 processor support is
[eb4x/ghidra-plugin-aeon](https://github.com/eb4x/ghidra-plugin-aeon) (Apache-2.0), downloaded at a fixed
commit and built into `bin2src/.cache/`. Your Ghidra installation is not changed. To open a project kept
with `-k` in the Ghidra window, use the same settings folder:

```
XDG_CONFIG_HOME="$PWD/bin2src/.cache/config" ghidraRun
```

## Limits

- Types, structures and most names are unknown, so expect many `undefined4` and `DAT_...`.
- DSP and cache instructions appear as calls such as `aeon_...()`.
- Some code may still be hidden in data, and a few data bytes may be decoded as code.
