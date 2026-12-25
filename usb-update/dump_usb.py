#!/usr/bin/env python3
"""Read the whole 16 MB main flash of a 27GP950 / 27GP95R over its USB cable. Changes nothing in it.

  python3 dump_usb.py OUT.bin            read the connected monitor, or continue an interrupted run
  python3 dump_usb.py 27GP950 OUT.bin    only this model; needed when both are connected by USB
  python3 dump_usb.py check FILE.bin     check a finished dump, no monitor needed

Every 64 KB is saved at once to OUT.bin.part. Ctrl-C is safe at any time; the same command
continues. A block that equals your old dump in ../fw counts as confirmed. Any other block is read
until two reads agree, so the first dump takes twice as long.

Afterwards, and before continuing, unplug the monitor's POWER CABLE for 10 seconds. The dump holds
your serial number and probably keys: keep it private.
"""

import fcntl
import hashlib
import json
import os
import shutil
import signal
import sys
import time

from lgmonitor import cli
from lgmonitor.errors import MonitorError
from lgmonitor.flash_access import BLOCK, BOOT_BYTE, FlashAccess
from lgmonitor.image import BANK_END, HEADER, HEADER_SIZE, Header, crc32
from lgmonitor.models import MODELS, format_version
from lgmonitor.monitor import Monitor
from lgmonitor.original_firmware import FLASH_SIZE
from lgmonitor.paths import DUMP_FOLDER, find_dump
from lgmonitor.usb_bridge import UsbBridge

MAX_FAILURES = 6
FREE_SPACE_RESERVE = 1 << 20
BANK_B_OFFSET = 0x7F0000  # from an address in bank A to the same one in bank B
MONITOR_DATA = 0xF00000  # from here on the monitor itself writes settings

# how long it takes, with and without an old dump to compare with
DURATION = {
    ("27GP950", True): "2.5 hours",
    ("27GP950", False): "4 to 5 hours, the first dump is read twice",
    ("27GP95R", True): "50 minutes",
    ("27GP95R", False): "1.5 hours, the first dump is read twice",
}


def load_reference(model) -> bytes | None:
    """The old dump to compare with."""
    path = find_dump(model)
    data = path.read_bytes() if path else b""
    return data if len(data) == FLASH_SIZE else None


# --- checking a dump


def _check_program(dump, name, offset, log) -> bool:
    fields = dump[offset + HEADER : offset + HEADER + HEADER_SIZE]
    selected = bool(dump[BOOT_BYTE] & 1) == (name == "B")
    if name == "B" and fields == b"\xff" * HEADER_SIZE and not selected:
        log("program in bank B: empty, and not selected")
        return True
    header = Header.parse(fields)
    valid = HEADER < header.program_start < header.program_end < BANK_END
    if valid:
        program = dump[offset + header.program_start : offset + header.program_end]
        valid = crc32(program) == header.program_crc
    log("program in bank %s: checksum %s" % (name, "OK" if valid else "WRONG"))
    return valid


def check_dump(dump, log=print) -> bool:
    """Checks that need no monitor. True if the size is right and both programs are intact."""
    size_ok = len(dump) == FLASH_SIZE
    digest = hashlib.sha256(dump).hexdigest()
    log("size %d %s, SHA-256 %s" % (len(dump), "OK" if size_ok else "WRONG", digest))
    if not size_ok:
        return False
    bank_a = _check_program(dump, "A", 0, log)
    bank_b = _check_program(dump, "B", BANK_B_OFFSET, log)
    boot_byte = dump[BOOT_BYTE]
    log("boot byte %02x: bank %s is selected" % (boot_byte, "B" if boot_byte & 1 else "A"))
    return bank_a and bank_b


def log_changes(dump, reference, log=print):
    ranges = []
    for address in range(0, FLASH_SIZE, BLOCK):
        end = address + BLOCK
        if dump[address:end] == reference[address:end]:
            continue
        if ranges and ranges[-1][1] == address:
            ranges[-1][1] = end
        else:
            ranges.append([address, end])
    text = ", ".join("%06x-%06x" % (start, end - 1) for start, end in ranges)
    log("different from the old dump: " + (text or "nothing"))


# --- reading


def read_block(flash, address, reference, log) -> bytes:
    """One block that is confirmed by the old dump or by a second equal read."""
    previous = None
    failures = 0
    while failures < MAX_FAILURES:
        try:
            if failures and failures % 2 == 0:
                flash.enter_again()
            data = flash.read_range(address, BLOCK)
            # outside flash mode, reads can return nonsense without any error
            if flash.read_id() != flash.chip_id:
                raise MonitorError("the monitor left flash mode")
        except MonitorError as error:
            failures += 1
            log("%06x: %s, trying again (%d)" % (address, error, failures))
            flash.sleep(0.5 * failures)
            continue
        if data == previous or reference and data == reference[address : address + BLOCK]:
            return data
        if previous is not None:
            failures += 1
            log("%06x: two reads differ, trying again (%d)" % (address, failures))
        previous = data
    raise MonitorError("%06x cannot be read reliably" % address)


class PartialDump:
    """OUT.part with the finished blocks, and OUT.part.json, which names their monitor."""

    def __init__(self, output, info):
        self.output = output
        self.path = output + ".part"
        self.info_path = self.path + ".json"
        self.source = {
            "model": info.model.name,
            "version": list(info.version),
            "spare_bank": info.spare_bank,
        }
        if os.path.exists(output):
            raise MonitorError("%s exists already, nothing done" % output)
        # private from the start: the dump holds a serial number and probably keys
        descriptor = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        self.file = os.fdopen(descriptor, "r+b")
        self.done = 0

    def __enter__(self):
        try:
            self._open()
        except BaseException:
            self.file.close()
            raise
        return self

    def __exit__(self, *_):
        self.file.close()

    def _open(self):
        try:
            fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise MonitorError("another run is writing this file") from None
        size = os.fstat(self.file.fileno()).st_size
        if size:
            self._check_source()
        else:
            with open(self.info_path, "w") as file:
                json.dump(self.source, file)
        self.done = min(size, FLASH_SIZE) // BLOCK * BLOCK
        self.file.truncate(self.done)  # an incomplete block is read again
        folder = os.path.dirname(os.path.abspath(self.output))
        if shutil.disk_usage(folder).free < FLASH_SIZE - self.done + FREE_SPACE_RESERVE:
            raise MonitorError("not enough free disk space")

    def _check_source(self):
        try:
            with open(self.info_path) as file:
                source = json.load(file)
        except (OSError, ValueError):
            raise MonitorError(
                "%s has no valid %s: delete or rename it to start again"
                % (self.path, os.path.basename(self.info_path))
            ) from None
        if source != self.source:
            raise MonitorError(
                "the unfinished file is from %s %s, this is %s %s"
                % (
                    source.get("model"),
                    source.get("version"),
                    self.source["model"],
                    self.source["version"],
                )
            )

    def last_block(self) -> bytes:
        self.file.seek(self.done - BLOCK)
        return self.file.read(BLOCK)

    def append(self, block):
        self.file.seek(self.done)
        self.file.write(block)
        self.file.flush()
        os.fsync(self.file.fileno())
        self.done += BLOCK

    def read_all(self) -> bytes:
        self.file.seek(0)
        return self.file.read()

    def finish(self):
        if os.path.exists(self.output):
            raise MonitorError(
                "%s appeared meanwhile; the data is in %s" % (self.output, self.path)
            )
        os.rename(self.path, self.output)
        os.remove(self.info_path)


def _read_missing_blocks(flash, partial, reference, log):
    if partial.done:
        address = partial.done - BLOCK
        if address < MONITOR_DATA:
            data = read_block(flash, address, reference, log)
            if data != partial.last_block():
                raise MonitorError(
                    "the last saved block differs from the monitor: other monitor or damaged file"
                )
        log("continuing at %06x" % partial.done)
    start, first = time.time(), partial.done
    while partial.done < FLASH_SIZE:
        partial.append(read_block(flash, partial.done, reference, log))
        seconds = max(time.time() - start, 0.001)
        speed = (partial.done - first) / seconds
        log(
            "%5.1f%%  %06x saved  %.1f KB/s, about %d min left"
            % (
                100 * partial.done / FLASH_SIZE,
                partial.done,
                speed / 1024,
                round((FLASH_SIZE - partial.done) / speed / 60),
            )
        )


def dump_flash(monitor, info, output, log=print) -> bytes | None:
    """Returns the finished data, or None if a check of it failed.

    Anything that stops it earlier leaves OUT.part for the next run.
    """
    with PartialDump(output, info) as partial:
        reference = load_reference(info.model)
        found = "found" if reference else "none, so every block is read twice (double the time)"
        log("old dump for comparison: " + found)
        flash = FlashAccess(monitor.bus, monitor.sleep)
        try:
            flash.enter()
            _read_missing_blocks(flash, partial, reference, log)
        finally:
            try:
                flash.leave()
            except Exception as error:  # must not hide the reason why it stopped
                log("could not leave flash mode: %s" % error)
            log(cli.POWER_CYCLE)
        dump = partial.read_all()
        good = check_dump(dump, log)
        if reference:
            log_changes(dump, reference, log)
        partial.finish()
    log("finished: %s%s" % (output, "" if good else "  BUT A CHECK FAILED, see above"))
    return dump if good else None


# --- command line


def parse_arguments(arguments):
    """Returns (command, model name or None, file, start without asking), or None if it is wrong."""
    ask = "--yes" not in arguments
    words = [word for word in arguments if word != "--yes"]
    command, model_name = "read", None
    if len(words) == 2 and words[0] == "check":
        command = words.pop(0)
    elif len(words) == 2 and words[0].upper() in MODELS:
        model_name = words.pop(0).upper()
    if len(words) != 1:
        return None
    path = words[0]
    if path.startswith("-") or path == "check" or path.upper() in MODELS:
        return None
    return command, model_name, path, ask


def prepare_output(path):
    if os.path.exists(path):
        raise MonitorError("%s exists already, nothing done" % path)
    folder = os.path.dirname(os.path.abspath(path))
    if folder == str(DUMP_FOLDER):
        DUMP_FOLDER.mkdir(exist_ok=True)
    if not os.path.isdir(folder):
        raise MonitorError("the folder for %s does not exist" % path)


def connect(model_name):
    monitor = Monitor(UsbBridge(model_name))
    try:
        info = monitor.info()
    except MonitorError as error:
        raise MonitorError(
            "%s\nIf it was in flash mode before: unplug its power cable for 10 seconds and try "
            "again." % error
        ) from None
    print(info)
    if not info.model:
        raise MonitorError(
            "firmware version %s of this monitor is not known" % format_version(info.version)
        )
    if model_name and info.model.name != model_name:
        raise MonitorError("the monitor says it is a %s, not a %s" % (info.model.name, model_name))
    return monitor, info


def confirm_start(info):
    has_reference = load_reference(info.model) is not None
    print("Reads 16 MB, about %s." % DURATION[info.model.name, has_reference])
    print("Read-only, but the monitor is in flash mode until its power cable is unplugged.")
    try:
        answer = input("Press Enter to start, or type anything to stop: ")
    except EOFError:
        answer = "no"
    if answer:
        raise MonitorError("stopped, nothing was read")


def _interrupt(*_):
    raise KeyboardInterrupt


def main(arguments):
    parsed = parse_arguments(arguments)
    if not parsed:
        print(__doc__)
        return 0 if arguments in (["-h"], ["--help"]) else 2
    command, model_name, path, ask = parsed
    if command == "check":
        with open(path, "rb") as file:
            return 0 if check_dump(file.read()) else 1

    prepare_output(path)
    cli.require_apps_closed()
    monitor, info = connect(model_name)
    if ask:
        confirm_start(info)
    # closing the terminal shall stop it as cleanly as Ctrl-C
    for number in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, _interrupt)
    try:
        with cli.keep_awake("-ims"):
            finished = dump_flash(monitor, info, path, lambda text: print(text, flush=True))
    except (MonitorError, OSError) as error:
        part = path + ".part"
        saved = os.path.getsize(part) // BLOCK if os.path.exists(part) else 0
        raise MonitorError(
            "%s\n%d of %d blocks are saved. To continue, run the same command again."
            % (error, saved, FLASH_SIZE // BLOCK)
        ) from error
    return 0 if finished else 1


if __name__ == "__main__":
    try:
        cli.run(
            main,
            interrupted="STOPPED by you. Finished blocks are saved; run the same command again to "
            "continue.",
        )
    except OSError as problem:
        print("STOPPED:", problem)
        sys.exit(1)
