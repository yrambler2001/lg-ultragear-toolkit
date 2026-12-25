"""Where the private files are. None of them is part of the repository."""

from pathlib import Path

TOOLS_FOLDER = Path(__file__).resolve().parent.parent
REPOSITORY = TOOLS_FOLDER.parent
DUMP_FOLDER = REPOSITORY / "fw"
PACKAGE_FOLDER = TOOLS_FOLDER


def find_dump(model) -> Path | None:
    """The dump of the scaler's flash, made with dump_usb.py or with a programmer."""
    for name in ("%s.bin", "%s 1.bin"):
        path = DUMP_FOLDER / (name % model.name.lower())
        if path.exists():
            return path
    return None
