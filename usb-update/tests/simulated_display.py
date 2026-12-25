"""A simulated patched monitor on the video cable: runs the real machine code of the patch."""

import functools

from lgmonitor import light_command as code
from lgmonitor.errors import MonitorError
from lgmonitor.image import unpack_program
from lgmonitor.monitor import REPLY_CHECKSUM, Monitor, checksum

from . import support
from .simulated_cpu import Cpu

WORK_AREA, MESSAGE, ANSWER = 0x6000000, 0x6100000, 0x6200000
SET_REQUEST = 0x03
UPDATES_PER_MESSAGE = 4  # 20 ms each


@functools.cache
def patched_program(model):
    return unpack_program(support.package(model).image)


def light_of(pair):
    level, current = pair
    return level * current


def original_level(brightness):
    """Level of the original firmware for a brightness setting, with its rounding."""
    x = ((brightness * 255 + 51) // 100 * 1000 + 128) // 255
    if x < 300:
        return 20 + (x * 30 + 151) // 300
    if x < 800:
        return 50 + ((x - 300) * 45 + 251) // 500
    return 95 + ((x - 800) * 14 + 101) // 200


def pair_for_brightness(brightness):
    """Level and current of the patched firmware for a brightness setting."""
    return original_level(brightness), min(255, brightness * brightness)


def step_towards(value, goal, step):
    if abs(goal - value) <= step:
        return goal
    return value + step if goal > value else value - step


class SimulatedDisplay:
    """The bus of a monitor.

    shown: level and LED current at the moment
    history: everything that was shown, also for a part of an update
    lose_every: every n-th message is lost
    lose_next_sets: so many of the next "set" messages are lost
    silent: the monitor does not answer at all
    """

    def __init__(self, model, brightness, lose_every=None):
        self.model = model
        self.brightness = brightness
        self.lose_every = lose_every
        self.lose_next_sets = 0
        self.silent = False
        self._messages = 0
        self._answer = b""
        self.hooks = model.hooks
        _, self._labels = code.build(self.hooks)
        self.cpu = Cpu(patched_program(model), self.hooks.free_code, self.hooks.free_code_size)
        self.memory = self.cpu.memory
        self.shown = self.own_pair()
        self.history = [self.shown]

    def monitor(self, sleep=support.no_wait):
        return Monitor(self, sleep)

    def own_pair(self):
        """What the monitor shows when no command is active."""
        return pair_for_brightness(self.brightness)

    def state(self, field):
        return self.memory.read(self.hooks.state_variable + field, 2)

    def update(self):
        """One backlight update of the firmware."""
        level, current = self.shown
        own_level, own_current = self.own_pair()
        memory = self.memory
        memory.write(WORK_AREA + code.WORK_ZONE_COUNT, 2, 2)
        for zone in (0, 2):
            memory.write(WORK_AREA + code.WORK_SHOWN_LEVELS + zone, level, 2)
            memory.write(WORK_AREA + code.WORK_ZONE_LEVELS + zone, own_level, 2)
        memory.write(WORK_AREA + code.WORK_SHOWN_CURRENT, current, 1)
        memory.write(WORK_AREA + code.WORK_CURRENT, own_current, 1)
        memory.write(WORK_AREA + code.WORK_STEP_UP, 1, 2)
        memory.write(WORK_AREA + code.WORK_STEP_DOWN, 1, 2)
        original = {self.hooks.backlight_update: lambda _registers: 0}
        self.cpu.run(self._labels["backlight_update"], [WORK_AREA], original)

        # what the original function does with the work area
        goal_level = memory.read(WORK_AREA + code.WORK_ZONE_LEVELS, 2)
        goal_current = memory.read(WORK_AREA + code.WORK_CURRENT, 1)
        old_current = memory.read(WORK_AREA + code.WORK_SHOWN_CURRENT, 1)
        level_step = memory.read(WORK_AREA + code.WORK_STEP_DOWN, 2)
        new = (
            step_towards(level, goal_level, level_step),
            step_towards(old_current, goal_current, 1),
        )
        if new[0] != level and new[1] != current:
            self.history.append((new[0], current))  # the level is sent first
        self.history.append(new)
        self.shown = new

    def settle(self, updates=400):
        """Wait until nothing changes any more. A fade never pauses for 14 updates."""
        unchanged = 0
        for _ in range(updates):
            before = self.shown
            self.update()
            unchanged = unchanged + 1 if self.shown == before else 0
            if unchanged == 14:
                return

    # --- bus interface

    def write(self, _address, data, _option=None):
        if self.silent:
            raise MonitorError("silent")
        for _ in range(UPDATES_PER_MESSAGE):
            self.update()
        self._messages += 1
        if self.lose_every and self._messages % self.lose_every == 0:
            return
        is_set = data[2] == SET_REQUEST
        if is_set and self.lose_next_sets:
            self.lose_next_sets -= 1
            return
        if is_set:
            self.handle_set(data)
        else:
            self._handle_get(data)

    def read(self, _address, length):
        self.update()
        return self._answer[:length]

    # --- DDC in the firmware

    def _store_message(self, data):
        for index, value in enumerate(data):
            self.memory.write(MESSAGE + index, value, 1)

    def handle_set(self, data):
        def original(_registers):
            if data[3] == 0x10:
                self.brightness = data[5]

        self._store_message(data)
        self.cpu.run(self._labels["set"], [MESSAGE], {self.hooks.set_handler: original})

    def _handle_get(self, data):
        answer_bytes = range(ANSWER, ANSWER + 11)

        def write_answer():
            high, low = {
                0x10: (0, self.brightness),
                0xC9: self.model.version,
                0xFB: (0, 1),
                0x50: (0, 2),
            }.get(data[3], (0, 0))
            answer = (0x6E, 0x88, 0x02, 0x00, data[3], 0x01, 0x00, 100, high, low)
            for address, value in zip(answer_bytes, answer, strict=False):
                self.memory.write(address, value, 1)

        def calculate_checksum(_registers=None):
            values = [self.memory.read(address, 1) for address in answer_bytes[:10]]
            return checksum(values, REPLY_CHECKSUM)

        def original(_registers):
            write_answer()
            self.memory.write(ANSWER + 10, calculate_checksum(), 1)
            return 8

        self._store_message(data)
        functions = {
            self.hooks.get_handler: original,
            self.hooks.checksum: calculate_checksum,
        }
        self.cpu.run(self._labels["get"], [MESSAGE, ANSWER], functions)
        self._answer = bytes(self.memory.read(address, 1) for address in answer_bytes)
