"""The monitor's "LG Monitor Controls" USB device: a HID to I2C bridge (macOS, through IOKit)."""

import ctypes
import random
import struct
import time

from .errors import MonitorError, NoMonitorFound
from .models import MODELS

VENDOR_ID = 0x043E
USAGE_PAGE = 0xFF00  # the 27GP950 has a second interface with page ff01, which is not used here
MODEL_BY_PRODUCT_ID = {model.usb_product_id: model.name for model in MODELS.values()}

REPORT_SIZE = 64
MAX_TRANSFER = 56
ANSWER_TIMEOUT = 0.6

REQUEST_WRITE = 3
REQUEST_READ = 4
# I2C options, as LG OnScreen Control uses them
OPTION_WHOLE = 3  # start, data, stop
OPTION_READ = 0x0B

CF_STRING_UTF8 = 0x08000100
CF_NUMBER_INT32 = 3
HID_REPORT_OUTPUT = 1


def choose_device(product_ids, model_name=None) -> int:
    """Index of the monitor to use among the connected ones."""
    matches = [
        index
        for index, product_id in enumerate(product_ids)
        if model_name in (None, MODEL_BY_PRODUCT_ID[product_id])
    ]
    connected = " and ".join(MODEL_BY_PRODUCT_ID[p] for p in product_ids) or "none"
    if not matches:
        raise NoMonitorFound(
            'no %s "LG Monitor Controls" USB device found (connected: %s)'
            % (model_name or "suitable", connected)
        )
    if len(matches) > 1:
        advice = "unplug one" if model_name else "say which model, or unplug one"
        raise MonitorError("more than one monitor on USB (%s): %s" % (connected, advice))
    return matches[0]


def _load_frameworks():
    """IOKit and CoreFoundation with the signatures of the functions used here."""
    folder = "/System/Library/Frameworks/%s.framework/%s"
    iokit = ctypes.CDLL(folder % ("IOKit", "IOKit"))
    core = ctypes.CDLL(folder % ("CoreFoundation", "CoreFoundation"))
    pointer, uint32, long, integer = (
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_long,
        ctypes.c_int,
    )
    callback = ctypes.CFUNCTYPE(
        None, pointer, integer, pointer, integer, uint32, ctypes.POINTER(ctypes.c_uint8), long
    )
    signatures = (
        (iokit.IOHIDManagerCreate, pointer, pointer, uint32),
        (iokit.IOHIDManagerSetDeviceMatching, None, pointer, pointer),
        (iokit.IOHIDManagerCopyDevices, pointer, pointer),
        (iokit.IOHIDDeviceGetProperty, pointer, pointer, pointer),
        (iokit.IOHIDDeviceOpen, integer, pointer, uint32),
        (iokit.IOHIDDeviceSetReport, integer, pointer, integer, long, pointer, long),
        (
            iokit.IOHIDDeviceRegisterInputReportCallback,
            None,
            pointer,
            pointer,
            long,
            callback,
            pointer,
        ),
        (iokit.IOHIDDeviceScheduleWithRunLoop, None, pointer, pointer, pointer),
        (core.CFSetGetCount, long, pointer),
        (core.CFSetGetValues, None, pointer, pointer),
        (core.CFStringCreateWithCString, pointer, pointer, ctypes.c_char_p, uint32),
        (core.CFNumberGetValue, ctypes.c_bool, pointer, long, pointer),
        (core.CFRunLoopGetCurrent, pointer),
        (core.CFRunLoopRunInMode, integer, pointer, ctypes.c_double, ctypes.c_bool),
    )
    for function, result, *arguments in signatures:
        function.restype = result
        function.argtypes = arguments
    return iokit, core, callback


class UsbBridge:
    """I2C access to the monitor's chips. The interface of every bus is write() and read()."""

    def __init__(self, model_name=None):
        self._iokit, self._core, callback_type = _load_frameworks()
        self._manager = self._iokit.IOHIDManagerCreate(None, 0)
        devices = self._find_devices()
        product_ids = [self._number(device, b"ProductID") for device in devices]
        self._device = devices[choose_device(product_ids, model_name)]
        error = self._iokit.IOHIDDeviceOpen(self._device, 0)
        if error:
            raise MonitorError("cannot open the USB device (0x%08x)" % (error & 0xFFFFFFFF))

        # the buffer and the callback must live as long as the device is used
        self._reports = []
        self._buffer = (ctypes.c_uint8 * REPORT_SIZE)()
        self._callback = callback_type(self._on_report)
        self._run_loop_mode = ctypes.c_void_p.in_dll(self._core, "kCFRunLoopDefaultMode")
        self._iokit.IOHIDDeviceRegisterInputReportCallback(
            self._device, self._buffer, REPORT_SIZE, self._callback, None
        )
        self._iokit.IOHIDDeviceScheduleWithRunLoop(
            self._device, self._core.CFRunLoopGetCurrent(), self._run_loop_mode
        )
        self._session = random.randrange(256)
        self._transaction = 0

    def _find_devices(self):
        self._iokit.IOHIDManagerSetDeviceMatching(self._manager, None)
        device_set = self._iokit.IOHIDManagerCopyDevices(self._manager)
        if not device_set:
            return []
        devices = (ctypes.c_void_p * self._core.CFSetGetCount(device_set))()
        self._core.CFSetGetValues(device_set, devices)
        return [
            device
            for device in devices
            if self._number(device, b"VendorID") == VENDOR_ID
            and self._number(device, b"ProductID") in MODEL_BY_PRODUCT_ID
            and self._number(device, b"PrimaryUsagePage") == USAGE_PAGE
        ]

    def _number(self, device, key):
        name = self._core.CFStringCreateWithCString(None, key, CF_STRING_UTF8)
        number = self._iokit.IOHIDDeviceGetProperty(device, name)
        value = ctypes.c_int32()
        if number and self._core.CFNumberGetValue(number, CF_NUMBER_INT32, ctypes.byref(value)):
            return value.value
        return None

    def _on_report(self, _context, _result, _sender, _type, _report_id, data, length):
        self._reports.append(bytes(data[:length]))

    def _send(self, request, address, length, option, data=b""):
        self._transaction = (self._transaction + 1) & 0xFF
        header = bytes([8, self._transaction, self._session, request])
        target = struct.pack("<I", length | option << 16 | address << 24)
        report = (header + target + data).ljust(REPORT_SIZE, b"\0")
        buffer = ctypes.create_string_buffer(report, REPORT_SIZE)
        error = self._iokit.IOHIDDeviceSetReport(
            self._device, HID_REPORT_OUTPUT, 0, buffer, REPORT_SIZE
        )
        if error:
            raise MonitorError("USB send failed (0x%08x)" % (error & 0xFFFFFFFF))

    def write(self, address, data, option=OPTION_WHOLE):
        if len(data) > MAX_TRANSFER:
            raise ValueError("at most %d bytes per transfer" % MAX_TRANSFER)
        self._send(REQUEST_WRITE, address, len(data), option, bytes(data))

    def read(self, address, length) -> bytes:
        if length > MAX_TRANSFER:
            raise ValueError("at most %d bytes per transfer" % MAX_TRANSFER)
        self._reports.clear()
        self._send(REQUEST_READ, address, length, OPTION_READ)
        deadline = time.time() + ANSWER_TIMEOUT
        while time.time() < deadline:
            self._core.CFRunLoopRunInMode(self._run_loop_mode, 0.02, True)
            while self._reports:
                report = self._reports.pop(0)
                if report[1] != self._transaction:
                    continue  # late answer to an earlier request
                received = report[0] - 4
                if report[3]:
                    raise MonitorError("I2C read error %d from %02x" % (report[3], address))
                if received != length:
                    raise MonitorError("short I2C read: %d of %d" % (received, length))
                return report[4 : 4 + length]
        raise MonitorError("no answer from the USB bridge")
