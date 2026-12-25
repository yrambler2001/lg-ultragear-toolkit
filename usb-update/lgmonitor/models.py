"""Everything that differs between the supported monitors and firmware versions.

The addresses are valid only for exactly the firmware version named here. To support another
version, find the same places in its program (see NOTES.md) and update this file.
"""

from dataclasses import dataclass

# The unpacked main program is loaded to this RAM address.
PROGRAM_BASE = 0x203800


@dataclass(frozen=True)
class CommandHooks:
    """RAM addresses the additional DDC commands need."""

    set_handler: int  # original function that handles a DDC "set" message
    get_handler: int  # original function that answers a DDC "get" message
    checksum: int  # original function that calculates the checksum of an answer
    backlight_update: int  # original function that sends the values to the LED driver, every 20 ms
    free_code: int  # a menu page nothing in the firmware uses; the new code replaces it
    free_code_size: int
    pair_variable: int  # 2 unused bytes, cleared at every start: level and current to show
    state_variable: int  # 14 unused bytes, cleared at every start: state of the fade


@dataclass(frozen=True)
class Model:
    name: str
    usb_product_id: int
    version: tuple[int, int]  # the firmware the patch was made for
    resource_version: str
    package_label: str  # versions of the other chips, only for the file name
    program_sha256: str  # flash 011000-1b0000
    resource_offset: int  # where the resources are in the flash
    test_versions: range  # minor versions that only our own test builds report
    # offsets in the unpacked program
    brightness_curves: int
    version_instruction: int
    backlight_code: int
    # RAM address of the function that returns the brightness setting
    read_brightness: int
    hooks: CommandHooks

    @property
    def version_text(self) -> str:
        return format_version(self.version)


def format_version(version) -> str:
    return "%d.%02d" % tuple(version)


MODELS = {
    model.name: model
    for model in (
        Model(
            name="27GP950",
            usb_product_id=0x9A8A,
            version=(4, 7),
            resource_version="2.0c",
            package_label="DV51_NV6.07",
            program_sha256="af2f44c02033043b9e578222c22a35235a607c1a402be51a00615d92e5ff758a",
            resource_offset=0x9A0000,
            test_versions=range(8, 12),
            brightness_curves=0x21DEDC,
            version_instruction=0x9EC2E,
            backlight_code=0xD6DF8,
            read_brightness=0x29E4BC,
            hooks=CommandHooks(
                set_handler=0x2A1AB6,
                get_handler=0x2A1FE5,
                checksum=0x2A09C2,
                backlight_update=0x2DC5DD,
                free_code=0x2C19AC,
                free_code_size=1714,
                pair_variable=0x54076E,
                state_variable=0x5415B4,
            ),
        ),
        Model(
            name="27GP95R",
            usb_product_id=0x9A39,
            version=(4, 2),
            resource_version="1.00",
            package_label="DV39",
            program_sha256="fb88e3799c802e1e8bc252fdee6b6c5e6d148a5e8d57f57458aef71d2c1645af",
            resource_offset=0x1B0000,
            test_versions=range(12, 16),
            brightness_curves=0x21BEDC,
            version_instruction=0x9EC86,
            backlight_code=0xD6E3E,
            read_brightness=0x29E514,
            hooks=CommandHooks(
                set_handler=0x2A1B0E,
                get_handler=0x2A203D,
                checksum=0x2A0A1A,
                backlight_update=0x2DC623,
                free_code=0x2C19FA,
                free_code_size=1714,
                pair_variable=0x53E71E,
                state_variable=0x53F564,
            ),
        ),
    )
}


def model_for_version(version) -> Model | None:
    """The monitor does not report its model name, but no version number is used by both models."""
    major, minor = version
    for model in MODELS.values():
        if (major, minor) == model.version or (major == 4 and minor in model.test_versions):
            return model
    return None
