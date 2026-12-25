"""Test data. Needs a private dump of each monitor in ../fw; without them, tests are skipped."""

import functools
import sys
import unittest

from lgmonitor.image import load_package
from lgmonitor.models import MODELS
from lgmonitor.package_builder import standard_package
from lgmonitor.paths import find_dump

M950 = MODELS["27GP950"]
M95R = MODELS["27GP95R"]
OTHER = {M950: M95R, M95R: M950}

HAVE_DUMPS = all(find_dump(model) for model in MODELS.values())
needs_dumps = unittest.skipUnless(HAVE_DUMPS, "needs the private dumps of both monitors in fw/")


def silent(*_args, **_options):
    """A log function that shows nothing."""


def no_wait(_seconds):
    """A sleep function that does not wait."""


@functools.cache
def dump(model) -> bytes:
    return find_dump(model).read_bytes()


@functools.cache
def package(model, with_light_command=True):
    return load_package(standard_package(model, with_light_command))


def patched_dump(model, with_light_command=True) -> bytes:
    """The flash of a monitor with the patch in bank B, and bank B selected."""
    flash = bytearray(dump(model))
    image = package(model, with_light_command).image
    flash[0x800000:0x9A0000] = image[0x010000:0x1B0000]
    flash[0x010000] |= 1
    return bytes(flash)


class ModelTestCase(unittest.TestCase):
    """Base class of tests that run for one model; see for_each_model."""

    model = None


def for_each_model(cls):
    """Replaces a test class by one class per model, so that they can run side by side."""
    module = sys.modules[cls.__module__]
    for model in MODELS.values():
        name = "%s_%s" % (cls.__name__, model.name)
        attributes = {"model": model, "__module__": cls.__module__}
        setattr(module, name, needs_dumps(type(name, (cls,), attributes)))
    return None
