"""DDC/CI over the video cable, for Macs with Apple Silicon (through IOKit)."""

import ctypes
import re
import time

from .errors import MonitorError
from .monitor import DDC_ADDRESS, HOST_ADDRESS, Monitor

CF_STRING_UTF8 = 0x08000100
KERN_SUCCESS = 0


class _Frameworks:
    """IOKit and CoreFoundation with the signatures of the functions used here."""

    def __init__(self):
        folder = "/System/Library/Frameworks/%s.framework/%s"
        self.iokit = iokit = ctypes.CDLL(folder % ("IOKit", "IOKit"))
        self.core = core = ctypes.CDLL(folder % ("CoreFoundation", "CoreFoundation"))
        pointer, uint32, integer = ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int
        text = ctypes.c_char_p
        i2c = (integer, pointer, uint32, uint32, pointer, uint32)
        signatures = (
            (iokit.IOServiceMatching, pointer, text),
            (
                iokit.IOServiceGetMatchingServices,
                integer,
                uint32,
                pointer,
                ctypes.POINTER(uint32),
            ),
            (iokit.IOIteratorNext, uint32, uint32),
            (iokit.IORegistryEntryCreateCFProperty, pointer, uint32, pointer, pointer, uint32),
            (iokit.IORegistryEntryGetPath, integer, uint32, text, text),
            (iokit.IOAVServiceCreateWithService, pointer, pointer, uint32),
            (iokit.IOAVServiceReadI2C, *i2c),
            (iokit.IOAVServiceWriteI2C, *i2c),
            (core.CFStringCreateWithCString, pointer, pointer, text, uint32),
            (core.CFStringGetCString, ctypes.c_bool, pointer, text, ctypes.c_long, uint32),
        )
        for function, result, *arguments in signatures:
            function.restype = result
            function.argtypes = arguments

    def services(self, class_name):
        iterator = ctypes.c_uint32()
        matching = self.iokit.IOServiceMatching(class_name)
        error = self.iokit.IOServiceGetMatchingServices(0, matching, ctypes.byref(iterator))
        if error != KERN_SUCCESS:
            return
        while service := self.iokit.IOIteratorNext(iterator):
            yield service

    def text_property(self, service, name) -> bytes | None:
        key = self.core.CFStringCreateWithCString(None, name, CF_STRING_UTF8)
        value = self.iokit.IORegistryEntryCreateCFProperty(service, key, None, 0)
        text = ctypes.create_string_buffer(64)
        if value and self.core.CFStringGetCString(value, text, len(text), CF_STRING_UTF8):
            return text.value
        return None

    def path(self, service) -> str:
        path = ctypes.create_string_buffer(4096)
        self.iokit.IORegistryEntryGetPath(service, b"IOService", path)
        return path.value.decode()


class VideoCableBus:
    """The same write() and read() as the USB bridge, but only for DDC/CI."""

    def __init__(self, frameworks, service):
        self._iokit = frameworks.iokit
        self._service = service
        self._av_service = None

    def write(self, _address, data, _option=None):
        # a new object for every request, because an old one can stop working without any error
        self._av_service = self._iokit.IOAVServiceCreateWithService(None, self._service)
        message = bytes(data[1:])  # macOS adds the first byte, the host address
        buffer = ctypes.create_string_buffer(message, len(message))
        for _ in range(2):  # once is often ignored
            self._iokit.IOAVServiceWriteI2C(
                self._av_service, DDC_ADDRESS, HOST_ADDRESS, buffer, len(message)
            )
            time.sleep(0.02)

    def read(self, _address, length) -> bytes:
        buffer = ctypes.create_string_buffer(length)
        if self._iokit.IOAVServiceReadI2C(
            self._av_service, DDC_ADDRESS, HOST_ADDRESS, buffer, length
        ):
            raise MonitorError("DDC read failed")
        return buffer.raw


def number_monitors(found):
    """[(path in the IO registry, monitor)] -> [(number, monitor)], sorted.

    The number is the display output of the Mac plus one (dispext0 is 1), so it stays the same as
    long as the monitor is connected.
    """
    numbered, others = {}, []
    for path, monitor in sorted(found, key=lambda item: item[0]):
        output = re.search(r"dispext(\d+)", path)
        number = int(output[1]) + 1 if output else None
        if number and number not in numbered:
            numbered[number] = monitor
        else:
            others.append(monitor)
    for monitor in others:  # an output without a number; not seen so far
        numbered[max(numbered, default=0) + 1] = monitor
    return sorted(numbered.items(), key=lambda item: item[0])


def connected_monitors():
    """[(number, monitor)] of all external monitors, whatever their make."""
    frameworks = _Frameworks()
    return number_monitors(
        (frameworks.path(service), Monitor(VideoCableBus(frameworks, service)))
        for service in frameworks.services(b"DCPAVServiceProxy")
        if frameworks.text_property(service, b"Location") == b"External"
    )
