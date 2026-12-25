"""Builds update packages in LG's format. Works offline; needs node for unpack.js and pack.js."""

import shutil
import subprocess
import tempfile
from pathlib import Path

from .errors import MonitorError
from .firmware_patch import PatchOptions, apply_patch
from .image import BANK_END, check_image, load_package, package_password, unpack_program
from .models import format_version
from .original_firmware import BANK_START, FLASH_SIZE, find_original
from .paths import PACKAGE_FOLDER, REPOSITORY

# what patch.py installs, with and without the additional DDC commands
STANDARD_PATCH = PatchOptions(curve=(20,), dim=0, fine=True, light_command=True)
BRIGHTNESS_ONLY_PATCH = PatchOptions(curve=(20,), dim=0, fine=True)


def package_path(model, options) -> Path:
    label = "FLATTEST" if options.flat else "MIN%d" % options.curve[0]
    if options.fixed_current is not None:
        label += "_CUR%d" % options.fixed_current
    if options.dim is not None:
        kind = "FADE" if options.light_command else "FINE" if options.fine else "DIM"
        label += "_%s%d" % (kind, options.dim)
    version = format_version(options.version or model.version)
    name = "MODEL_%s_SV%s_%s_%s.zip" % (model.name, version, model.package_label, label)
    return PACKAGE_FOLDER / name


def _run(*command, folder=None):
    result = subprocess.run(
        [str(part) for part in command], cwd=folder, capture_output=True, text=True
    )
    if result.returncode:
        output = (result.stdout + result.stderr).strip()[-600:]
        raise MonitorError("%s failed: %s" % (Path(command[0]).name, output))


def _only_file(folder, pattern) -> Path:
    files = list(folder.glob(pattern))
    if len(files) != 1:
        raise MonitorError("expected one %s in %s" % (pattern, folder))
    return files[0]


def _patch_image(image, model, options, folder) -> tuple[bytes, int]:
    """Unpack, patch and pack again. Returns the image and the number of changed program bytes."""
    dump = folder / "full.bin"
    dump.write_bytes(image.ljust(FLASH_SIZE, b"\xff"))
    _run("node", REPOSITORY / "unpack.js", "-o", folder / "unpacked", dump)
    parts = _only_file(folder / "unpacked", "*")
    program_file = parts / "main_app" / "main_app.bin"
    original = program_file.read_bytes()
    patched = apply_patch(original, model, options)
    program_file.write_bytes(patched)
    _run("node", REPOSITORY / "pack.js", "-o", folder / "packed", "--base", dump, parts)
    result = _only_file(folder / "packed", "*.bin").read_bytes()[: len(image)]

    check_image(result, model)
    same_start = result[:BANK_START] == image[:BANK_START]
    same_resources = result[BANK_END:-4] == image[BANK_END:-4]
    if not (same_start and same_resources and unpack_program(result) == patched):
        raise MonitorError("packing changed something else than the program")
    changed = sum(a != b for a, b in zip(original, patched, strict=True))
    return result, changed


def _write_contents(folder, image, model, version, label, stock_package):
    """The files of the package: LG's own with another scaler image, or only the scaler image."""
    image_folder = folder / "images" / "Scaler"
    list_file = folder / "images.txt"
    if stock_package:
        password = package_password(model)
        _run("/usr/bin/unzip", "-q", "-P", password, stock_package, "-d", folder)
        old_image = _only_file(image_folder, "*.bin")
        old_image.unlink()
        old_name = old_image.name
        contents = list_file.read_bytes().decode()
    else:
        image_folder.mkdir(parents=True)
        old_name = "original.bin"
        contents = "img=images/Scaler/%s\narea=\nver=%s\nres=%s\n" % (
            old_name,
            model.version_text,
            model.resource_version,
        )
    byte_sum = sum(image) & 0xFFFFFFFF
    new_name = "%s_MSTAR_MST9W00V4_V%s_0x%08X_%s.bin" % (model.name, version, byte_sum, label)
    (image_folder / new_name).write_bytes(image)
    old_version = contents.split("ver=")[1].split()[0]
    contents = contents.replace(old_name, new_name)
    contents = contents.replace("ver=" + old_version, "ver=" + version, 1)
    list_file.write_bytes(contents.encode())


def build_package(model, options, output=None) -> tuple[Path, int]:
    """Returns the path of the package and the number of changed program bytes."""
    output = Path(output) if output else package_path(model, options)
    if output.exists():
        raise MonitorError("already exists: %s" % output)
    image, stock_package = find_original(model)
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary)
        new_image, changed = _patch_image(image, model, options, folder)
        contents = folder / "contents"
        contents.mkdir()
        version = format_version(options.version or model.version)
        label = package_path(model, options).stem.split(model.package_label + "_")[1].lower()
        _write_contents(contents, new_image, model, version, label, stock_package)
        package = folder / "package.zip"
        zip_options = ("-q", "-X", "-D", "-P", package_password(model), "-r")
        _run("zip", *zip_options, package, "images", "images.txt", folder=contents)
        if load_package(package, model).image != new_image:
            raise MonitorError("the finished package holds another image")
        shutil.move(package, output)
    return output, changed


def standard_package(model, with_light_command=True) -> Path:
    """The package patch.py installs; built if it does not exist yet."""
    options = STANDARD_PATCH if with_light_command else BRIGHTNESS_ONLY_PATCH
    path = package_path(model, options)
    if not path.exists():
        print("building the package for the %s ..." % model.name, flush=True)
        build_package(model, options)
    return path
