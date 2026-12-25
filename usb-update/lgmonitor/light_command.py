"""The additional DDC commands E0 and E1: machine code that is added to the monitor's firmware.

E0 (pair):  level x 256 + LED current, shown at once. 0 = the monitor's own brightness.
E1 (light): position on the brightness scale x 100. 0 = no light, 1 to 10000 = 0.01 to 100.00,
            65535 = back to the monitor's own brightness. The monitor fades there by itself.
            A "get" answers with the maximum 10000, which is how the tools recognise the patch.

Light = level x current. Level (20 to 109) is what the original firmware changes with the
brightness, current (0 to 255) is the LED current. The backlight is updated every 20 ms, and one
update sends only one of the two numbers to the LED driver. Changing both at once would flash, so a
fade changes one per step.

The code replaces a menu page that nothing in the firmware uses. The original functions stay as they
are; only the calls of three of them are redirected to the new code (see install).
"""

from .aeon_assembler import (
    R0,
    R3,
    R4,
    R5,
    R6,
    R7,
    R8,
    R9,
    R10,
    STACK,
    Assembler,
    encode_call,
    upper_half,
)
from .errors import MonitorError
from .models import PROGRAM_BASE
from .monitor import LIGHT_MAXIMUM, VCP_LIGHT, VCP_PAIR

LIGHT_OFF = 0xFFFF  # value of E1 for "back to the monitor's own brightness"
MIN_LEVEL = 20
MAX_LIGHT = 109 * 255  # the original maximum in the normal picture modes; more is refused
ORIGINAL_MINIMUM = 20 * 255  # light of the original firmware at brightness 0

# State of the fade, offsets in 14 bytes of RAM that nothing else uses
ST_WANTED = 0  # light to reach; 1 = dark, 0 = the monitor's own brightness
ST_ACTIVE = 2  # 0 = no fade, 1 = new value, 2 = running
ST_NEXT_CURRENT = 4  # current to set in the next step, 0 = none
ST_PHASE = 6  # changes between 0 and 1 with every step
ST_LIGHT = 8  # light the fade has reached, 32 bits
ST_POSITION = 12  # the value of E1, for "get"

# Offsets in the work area of the original backlight update
WORK_SHOWN_LEVELS = 0xDC  # levels the LED driver has now, 16 bits per zone
WORK_SHOWN_CURRENT = 0x199  # current the LED driver has now
WORK_ZONE_COUNT = 0x1A0
WORK_ZONE_LEVELS = 0x1A2  # wanted levels, 16 bits per zone
WORK_STEP_UP = 0x214  # how much a level may change per update
WORK_STEP_DOWN = 0x216
WORK_CURRENT = 0x21C  # wanted current

# Registers with a fixed meaning in _set_light
POSITION, WHOLE, LOWER_LEVEL = 10, 11, 12
LIGHT_REGISTERS = (R9, POSITION, WHOLE, LOWER_LEVEL)
LIGHT_FRAME = 20
# Registers with a fixed meaning during a fade step
TO_DARK = R8  # 1 = the light shall go off
STATE = 10  # address of the state
LEVEL, CURRENT, LIGHT = 11, 12, 13  # as they are now; LIGHT is the exact value the fade follows
GOAL_LEVEL, GOAL_CURRENT, GOAL_LIGHT = 14, 15, 16
DIRECTION = 17  # 0 = the light has arrived, 1 = rising, 2 = falling
WANTED = 18  # ST_WANTED
FADE_REGISTERS = tuple(range(STATE, WANTED + 1))
FADE_FRAME = 36


def _push(asm, registers, size):
    asm.addi(STACK, STACK, -size)
    for index, register in enumerate(registers):
        asm.sw(4 * index, STACK, register)


def _pop(asm, registers, size):
    for index, register in enumerate(registers):
        asm.lwz(register, 4 * index, STACK)
    asm.addi(STACK, STACK, size)


def _load_pair(asm, hooks, d, scratch):
    asm.movhi(scratch, upper_half(hooks.pair_variable))
    asm.lhz(d, hooks.pair_variable & 0xFFFF, scratch)


def _store_pair(asm, hooks, value, scratch):
    """One 16-bit store, so that level and current always belong together."""
    asm.movhi(scratch, upper_half(hooks.pair_variable))
    asm.sh(hooks.pair_variable & 0xFFFF, scratch, value)


def _unused_page(asm, _hooks):
    """The menu page that is replaced. Nothing calls it; if something did, it would do nothing."""
    asm.movi(R3, 0)
    asm.ret()


def _set_handler(asm, hooks):
    """Replaces the call of the original function for DDC "set" messages.

    r3 = message: byte 3 is the code, bytes 4 and 5 the value. Codes of the original firmware are
    passed on.
    """
    asm.label("set")
    asm.lbz(R7, 3, R3)
    asm.li(R6, VCP_PAIR)
    asm.beq(R7, R6, "set_pair")
    asm.li(R6, VCP_LIGHT)
    asm.beq(R7, R6, "set_light")
    asm.j(hooks.set_handler)


def _set_pair(asm, hooks):
    """E0: show this level and current at once. Ignored if brighter than the original maximum."""
    asm.label("set_pair")
    asm.lbz(R6, 4, R3)
    asm.lbz(R5, 5, R3)
    asm.mul(R7, R6, R5)
    # too bright: ignore
    asm.li(R4, MAX_LIGHT)
    asm.bgtu(R7, R4, "set_done")
    # stop a fade, then store the pair
    asm.slli(R6, R6, 8)
    asm.add(R6, R5)
    asm.load_address(R4, hooks.state_variable)
    asm.sh(ST_ACTIVE, R4, R0)
    _store_pair(asm, hooks, R6, R7)

    asm.label("set_done")
    asm.ret()


def _level_for_setting(asm, _hooks):
    """r3 = brightness setting, a whole number -> r3 = level, rounded like the original."""
    asm.label("level_for_setting")
    # R3 = setting on a scale from 0 to 1000, through 0 to 255
    asm.li(R4, 255)
    asm.mul(R3, R3, R4)
    asm.addi(R3, R3, 51)
    asm.li(R5, 100)
    asm.divu(R3, R3, R5)
    asm.li(R5, 1000)
    asm.mul(R3, R3, R5)
    asm.addi_long(R3, R3, 128)
    asm.divu(R3, R3, R4)
    # 0 to 30%: level 20 to 50
    asm.li(R4, 300)
    asm.bleu(R4, R3, "from_30_percent")
    asm.li(R5, 30)
    asm.mul(R3, R3, R5)
    asm.addi_long(R3, R3, 151)
    asm.divu(R3, R3, R4)
    asm.addi(R3, R3, 20)
    asm.ret()

    asm.label("from_30_percent")
    asm.li(R5, 800)
    asm.bleu(R5, R3, "from_80_percent")
    # 30 to 80%: level 50 to 95
    asm.sub(R3, R3, R4)
    asm.li(R5, 45)
    asm.mul(R3, R3, R5)
    asm.addi_long(R3, R3, 251)
    asm.li(R5, 500)
    asm.divu(R3, R3, R5)
    asm.addi(R3, R3, 50)
    asm.ret()

    asm.label("from_80_percent")
    # 80 to 100%: level 95 to 109
    asm.sub(R3, R3, R5)
    asm.li(R5, 14)
    asm.mul(R3, R3, R5)
    asm.addi(R3, R3, 101)
    asm.li(R5, 200)
    asm.divu(R3, R3, R5)
    asm.addi(R3, R3, 95)
    asm.ret()


def _set_light(asm, hooks):
    """E1: convert the position on the brightness scale to light and start the fade.

    At whole numbers this is exactly the light of the brightness setting. In between, the level is
    interpolated and the current is the square of the position, at most 255.
    """
    asm.label("set_light")
    asm.lbz(R6, 4, R3)
    asm.lbz(R5, 5, R3)
    asm.slli(R6, R6, 8)
    asm.add(R6, R5)
    # R6 = value. 65535: light 0, which means the own brightness
    asm.movi(R3, 0)
    asm.li(R4, LIGHT_OFF)
    asm.beq(R6, R4, "store_light")
    # more than 10000: ignore
    asm.li(R4, LIGHT_MAXIMUM)
    asm.bgtu(R6, R4, "set_done")
    # 0: light 1, which means dark
    asm.movi(R3, 1)
    asm.beq(R6, R0, "store_light")
    _push(asm, LIGHT_REGISTERS, LIGHT_FRAME)
    # WHOLE = whole part of the position, at most 99
    asm.mov(POSITION, R6)
    asm.li(R4, 100)
    asm.divu(WHOLE, R6, R4)
    asm.li(R5, 99)
    asm.bleu(WHOLE, R5, "whole_ok")
    asm.mov(WHOLE, R5)

    asm.label("whole_ok")
    # R3 = 100 x level, between the levels of the two whole settings
    asm.mov(R3, WHOLE)
    asm.jal("level_for_setting")
    asm.mov(LOWER_LEVEL, R3)
    asm.mov(R3, WHOLE)
    asm.addi(R3, R3, 1)
    asm.jal("level_for_setting")
    asm.sub(R3, R3, LOWER_LEVEL)
    asm.li(R4, 100)
    asm.mul(R5, WHOLE, R4)
    asm.sub(R5, POSITION, R5)
    asm.mul(R3, R3, R5)
    asm.mul(LOWER_LEVEL, LOWER_LEVEL, R4)
    asm.add(R3, LOWER_LEVEL)
    # R5 = 256 x current. The current is full from position 16 up
    asm.mov(R5, POSITION)
    asm.li(R4, 1600)
    asm.bleu(R5, R4, "square_ok")
    asm.mov(R5, R4)

    asm.label("square_ok")
    asm.mul(R5, R5, R5)
    asm.slli(R5, R5, 8)
    asm.li(R4, 10000)
    asm.divu(R5, R5, R4)
    asm.li(R4, 65280)
    asm.bleu(R5, R4, "current_ok")
    asm.mov(R5, R4)

    asm.label("current_ok")
    # R3 = level x current, rounded, at least 20
    asm.mul(R3, R3, R5)
    asm.addi_long(R3, R3, 12800)
    asm.li(R4, 25600)
    asm.divu(R3, R3, R4)
    asm.li(R4, 20)
    asm.bleu(R4, R3, "light_ok")
    asm.mov(R3, R4)

    asm.label("light_ok")
    asm.mov(R6, POSITION)
    _pop(asm, LIGHT_REGISTERS, LIGHT_FRAME)

    asm.label("store_light")
    asm.load_address(R4, hooks.state_variable)
    asm.sh(ST_POSITION, R4, R6)
    asm.sh(ST_WANTED, R4, R3)
    asm.li(R5, 1)
    asm.sh(ST_ACTIVE, R4, R5)
    asm.ret()


def _get_handler(asm, hooks):
    """Replaces the call of the original function for DDC "get" messages.

    r3 = message, r4 = buffer for the answer; returns the length of the answer, like the original.
    """
    asm.label("get")
    asm.lbz(R7, 3, R3)
    asm.li(R6, VCP_PAIR)
    asm.beq(R7, R6, "get_pair")
    asm.li(R6, VCP_LIGHT)
    asm.beq(R7, R6, "get_light")
    asm.j(hooks.get_handler)

    asm.label("get_pair")
    _load_pair(asm, hooks, R7, R7)
    asm.li(R6, LIGHT_OFF)
    asm.b("answer")

    asm.label("get_light")
    asm.load_address(R5, hooks.state_variable)
    asm.li(R7, LIGHT_OFF)
    asm.li(R6, LIGHT_MAXIMUM)
    asm.lhz(R8, ST_ACTIVE, R5)
    asm.beqz(R8, "answer")
    asm.lhz(R7, ST_POSITION, R5)

    asm.label("answer")
    asm.addi(STACK, STACK, -16)
    # R7 = value, R6 = maximum
    asm.sw(8, STACK, R7)
    asm.sw(12, STACK, R6)
    asm.sw(4, STACK, R9)
    asm.sw(0, STACK, R10)
    # let the original function write its answer "unknown code", then put our values into it
    asm.mov(R10, R4)
    asm.jal(hooks.get_handler)
    # result code "no error", value, maximum, checksum
    asm.sb(3, R10, R0)
    asm.lwz(R7, 8, STACK)
    asm.sb(9, R10, R7)
    asm.srli(R7, R7, 8)
    asm.sb(8, R10, R7)
    asm.lwz(R6, 12, STACK)
    asm.sb(7, R10, R6)
    asm.srli(R6, R6, 8)
    asm.sb(6, R10, R6)
    asm.mov(R3, R10)
    asm.jal(hooks.checksum)
    asm.sb(10, R10, R3)
    asm.li(R3, 8)
    asm.lwz(R10, 0, STACK)
    asm.lwz(R9, 4, STACK)
    asm.addi(STACK, STACK, 16)
    asm.ret()


def _backlight_update(asm, hooks):
    """Replaces the call of the original backlight update, every 20 ms.

    r3 = work area. Puts our values there and lets the original function send them.
    """
    asm.label("backlight_update")
    asm.load_address(R4, hooks.state_variable)
    asm.lhz(R7, ST_ACTIVE, R4)
    asm.bne(R7, R0, "fade")
    _load_pair(asm, hooks, R5, R7)
    # R6 = level, R5 = current; level 0 = the command is not in use
    asm.srli(R6, R5, 8)
    asm.beq(R6, R0, "original_update")

    asm.label("show_pair")
    asm.sb(WORK_CURRENT, R3, R5)
    asm.lbz(R5, WORK_CURRENT, R3)
    # level: go there in one step
    asm.li(R4, 255)
    asm.sh(WORK_STEP_UP, R3, R4)
    asm.sh(WORK_STEP_DOWN, R3, R4)
    # current: the original code moves it by 1 per update. Put the present value next to the wanted
    # one, so that it does the last step and sends the result
    asm.lbz(R4, WORK_SHOWN_CURRENT, R3)
    asm.beq(R4, R5, "zones")
    asm.addi(R7, R5, 1)
    asm.bgtu(R4, R5, "current_near")
    asm.addi(R7, R5, -1)

    asm.label("current_near")
    asm.sb(WORK_SHOWN_CURRENT, R3, R7)

    asm.label("zones")
    asm.lhz(R5, WORK_ZONE_COUNT, R3)
    asm.beqz(R5, "original_update")
    asm.mov(R4, R3)

    asm.label("zone_loop")
    asm.lhz(R7, WORK_ZONE_LEVELS, R4)
    # a zone that is off stays off
    asm.beqz(R7, "zone_next")
    asm.sh(WORK_ZONE_LEVELS, R4, R6)

    asm.label("zone_next")
    asm.addi(R4, R4, 2)
    asm.addi(R5, R5, -1)
    asm.bnez(R5, "zone_loop")

    asm.label("original_update")
    asm.j(hooks.backlight_update)


def _fade_begin(asm, hooks):
    """One step of the fade: find out where it is.

    One update sends only one number to the LED driver, so every step changes either the level or
    the current.
    """
    asm.label("fade")
    # nothing to do while the backlight is off
    asm.lhz(R5, WORK_ZONE_COUNT, R3)
    asm.beqz(R5, "original_update")
    asm.mov(R4, R3)

    asm.label("find_lit_zone")
    asm.lhz(R6, WORK_ZONE_LEVELS, R4)
    asm.bnez(R6, "fade_start")
    asm.addi(R4, R4, 2)
    asm.addi(R5, R5, -1)
    asm.bnez(R5, "find_lit_zone")
    asm.j(hooks.backlight_update)

    asm.label("fade_start")
    _push(asm, FADE_REGISTERS, FADE_FRAME)
    asm.load_address(STATE, hooks.state_variable)
    # the goal, if it is the monitor's own brightness
    asm.mov(GOAL_LEVEL, R6)
    asm.lbz(GOAL_CURRENT, WORK_CURRENT, R3)
    asm.li(R4, 1)
    asm.bne(R7, R4, "fade_running")
    # a new value: start from what is lit now
    asm.sh(ST_PHASE, STATE, R4)
    asm.li(R4, 2)
    asm.sh(ST_ACTIVE, STATE, R4)
    asm.sh(ST_NEXT_CURRENT, STATE, R0)
    asm.lhz(LEVEL, WORK_SHOWN_LEVELS, R3)
    asm.lbz(CURRENT, WORK_SHOWN_CURRENT, R3)
    asm.mul(LIGHT, LEVEL, CURRENT)
    asm.b("check_next_current")

    asm.label("fade_running")
    _load_pair(asm, hooks, CURRENT, R7)
    asm.srli(LEVEL, CURRENT, 8)
    asm.andi(CURRENT, CURRENT, 255)
    asm.lwz(LIGHT, ST_LIGHT, STATE)

    asm.label("check_next_current")
    asm.lhz(R7, ST_NEXT_CURRENT, STATE)
    asm.beqz(R7, "choose_goal")
    # the level was lowered in the last step, now raise the current
    asm.mov(CURRENT, R7)
    asm.sh(ST_NEXT_CURRENT, STATE, R0)
    asm.b("step_done")


def _fade_goal(asm, _hooks):
    """Choose level and current for the wanted light.

    From the original minimum (light 5100) up, the current is full and the level does the work, as
    in the original firmware. Below it, the level stays at 20 and the current does the work.
    """
    asm.label("choose_goal")
    asm.lhz(WANTED, ST_WANTED, STATE)
    asm.beq(WANTED, R0, "goal_known")
    asm.li(GOAL_LEVEL, 20)
    asm.movi(GOAL_CURRENT, 0)
    # dark: level 20, current 0
    asm.bgtu(GOAL_LEVEL, WANTED, "goal_known")
    asm.li(R4, ORIGINAL_MINIMUM)
    asm.bgtu(R4, WANTED, "goal_below_original")
    # level = light / 255, rounded up
    asm.li(R5, 255)
    asm.mov(GOAL_LEVEL, WANTED)
    asm.addi(GOAL_LEVEL, GOAL_LEVEL, 127)
    asm.addi(GOAL_LEVEL, GOAL_LEVEL, 127)
    asm.divu(GOAL_LEVEL, GOAL_LEVEL, R5)
    # current = light / level, rounded, at most 255
    asm.srli(GOAL_CURRENT, GOAL_LEVEL, 1)
    asm.add(GOAL_CURRENT, WANTED)
    asm.divu(GOAL_CURRENT, GOAL_CURRENT, GOAL_LEVEL)
    asm.bleu(GOAL_CURRENT, R5, "goal_known")
    asm.mov(GOAL_CURRENT, R5)
    asm.b("goal_known")

    asm.label("goal_below_original")
    # current = light / 20, then level = light / current, rounded
    asm.li(R4, 20)
    asm.divu(GOAL_CURRENT, WANTED, R4)
    asm.srli(GOAL_LEVEL, GOAL_CURRENT, 1)
    asm.add(GOAL_LEVEL, WANTED)
    asm.divu(GOAL_LEVEL, GOAL_LEVEL, GOAL_CURRENT)


def _fade_dark(asm, _hooks):
    """Switching the light off or on: one clean step between current 0 and the lowest light."""
    asm.label("goal_known")
    asm.movi(TO_DARK, 0)
    asm.bne(GOAL_CURRENT, R0, "goal_checked")
    asm.movi(TO_DARK, 1)

    asm.label("goal_checked")
    asm.bne(CURRENT, R0, "is_lit")
    asm.beq(TO_DARK, R0, "wake")
    # dark, and it shall stay dark: only the level may still change, nobody sees it
    asm.beq(LEVEL, GOAL_LEVEL, "dark_reached")
    asm.mov(LEVEL, GOAL_LEVEL)
    asm.b("step_done")

    asm.label("dark_reached")
    asm.beq(WANTED, R0, "fade_done")
    asm.b("step_done")

    asm.label("wake")
    # from dark to light: first level 20, then current 1
    asm.li(R4, 20)
    asm.beq(LEVEL, R4, "first_light")
    asm.mov(LEVEL, R4)
    asm.b("step_done")

    asm.label("first_light")
    asm.li(CURRENT, 1)
    asm.li(LIGHT, 20)
    asm.b("step_done")

    asm.label("is_lit")
    asm.beq(TO_DARK, R0, "move_light")
    # from light to dark: first go to the lowest light
    asm.li(GOAL_LEVEL, 20)
    asm.li(GOAL_CURRENT, 1)


def _fade_light(asm, _hooks):
    """Move the light 1/16 closer to the goal."""
    asm.label("move_light")
    asm.mul(GOAL_LIGHT, GOAL_LEVEL, GOAL_CURRENT)
    asm.movi(DIRECTION, 0)
    asm.beq(LIGHT, GOAL_LIGHT, "light_moved")
    asm.srli(R4, LIGHT, 4)
    asm.addi(R4, R4, 1)
    asm.bgtu(LIGHT, GOAL_LIGHT, "light_falls")
    asm.movi(DIRECTION, 1)
    asm.add(LIGHT, R4)
    asm.bleu(LIGHT, GOAL_LIGHT, "light_moved")
    asm.mov(LIGHT, GOAL_LIGHT)
    asm.b("light_moved")

    asm.label("light_falls")
    asm.movi(DIRECTION, 2)
    asm.sub(LIGHT, LIGHT, R4)
    asm.bgtu(LIGHT, GOAL_LIGHT, "light_moved")
    asm.mov(LIGHT, GOAL_LIGHT)

    asm.label("light_moved")
    asm.bne(LEVEL, GOAL_LEVEL, "move_pair")
    asm.bne(CURRENT, GOAL_CURRENT, "move_pair")
    # level and current are where they shall be
    asm.mov(LIGHT, GOAL_LIGHT)
    asm.beq(TO_DARK, R0, "goal_reached")
    asm.movi(CURRENT, 0)
    asm.b("step_done")

    asm.label("goal_reached")
    asm.beq(WANTED, R0, "fade_done")
    asm.b("step_done")


def _fade_opposite(asm, _hooks):
    """Level and current have to go in opposite directions.

    The level creeps while the current does the work.
    """
    asm.label("move_pair")
    # R7 = 1 in every other step
    asm.lhz(R7, ST_PHASE, STATE)
    asm.li(R4, 1)
    asm.sub(R7, R4, R7)
    asm.sh(ST_PHASE, STATE, R7)
    asm.bgtu(GOAL_CURRENT, CURRENT, "current_must_rise")
    asm.beq(CURRENT, GOAL_CURRENT, "follow_light")
    asm.bleu(GOAL_LEVEL, LEVEL, "follow_light")
    asm.b("opposite")

    asm.label("current_must_rise")
    asm.bleu(LEVEL, GOAL_LEVEL, "follow_light")

    asm.label("opposite")
    asm.bne(LIGHT, GOAL_LIGHT, "creep")
    asm.beq(WANTED, R0, "creep")
    # The light has arrived and the current is small: another pair with the same light is just as
    # good, if its level is 20 to 40
    asm.li(R4, 16)
    asm.bleu(R4, CURRENT, "creep")
    asm.srli(R5, CURRENT, 1)
    asm.add(R5, GOAL_LIGHT)
    asm.divu(R5, R5, CURRENT)
    asm.li(R4, 20)
    asm.bgtu(R4, R5, "creep")
    asm.li(R4, 40)
    asm.bgtu(R5, R4, "creep")
    asm.mov(LEVEL, R5)
    asm.b("step_done")

    asm.label("creep")
    # below current 8 a single step would be visible
    asm.li(R4, 8)
    asm.bgtu(R4, CURRENT, "follow_light")
    asm.beq(R7, R0, "follow_light")
    asm.beq(DIRECTION, R0, "creep_step")
    asm.bgtu(GOAL_CURRENT, CURRENT, "creep_while_rising")
    asm.li(R4, 2)
    asm.bne(DIRECTION, R4, "follow_light")
    asm.sub(R5, GOAL_LEVEL, LEVEL)
    asm.bleu(R5, R4, "follow_light")
    asm.b("creep_step")

    asm.label("creep_while_rising")
    asm.li(R4, 1)
    asm.bne(DIRECTION, R4, "follow_light")

    asm.label("creep_step")
    asm.bgtu(GOAL_LEVEL, LEVEL, "creep_up")
    asm.addi(LEVEL, LEVEL, -1)
    asm.b("step_done")

    asm.label("creep_up")
    asm.addi(LEVEL, LEVEL, 1)
    asm.b("step_done")


def _fade_brighter(asm, _hooks):
    """Follow the light upwards: the current first, then the level."""
    asm.label("follow_light")
    asm.mul(R7, LEVEL, CURRENT)
    asm.bgtu(R7, LIGHT, "darker")
    asm.bleu(GOAL_CURRENT, CURRENT, "raise_level")
    # R5 = new current: light / level, at least one step, not beyond the goal
    asm.divu(R5, LIGHT, LEVEL)
    asm.mov(R4, CURRENT)
    asm.addi(R4, R4, 1)
    asm.bgtu(R5, R4, "raise_limited")
    asm.mov(R5, R4)

    asm.label("raise_limited")
    asm.bleu(R5, GOAL_CURRENT, "raise_checked")
    asm.mov(R5, GOAL_CURRENT)

    asm.label("raise_checked")
    # R6 = the light with it. It must not be brighter than the goal
    asm.mul(R6, LEVEL, R5)
    asm.bleu(R6, GOAL_LIGHT, "raise_current")
    asm.bleu(R6, LIGHT, "raise_current")
    asm.bne(LIGHT, GOAL_LIGHT, "step_done")
    # cannot be avoided: lower the level now and raise the current in the next step
    asm.divu(R6, GOAL_LIGHT, R5)
    asm.bgtu(LEVEL, R6, "detour_level")
    asm.mov(LEVEL, GOAL_LEVEL)
    asm.b("detour_store")

    asm.label("detour_level")
    asm.mov(LEVEL, R6)
    asm.bgtu(LEVEL, GOAL_LEVEL, "detour_store")
    asm.mov(LEVEL, GOAL_LEVEL)

    asm.label("detour_store")
    asm.sh(ST_NEXT_CURRENT, STATE, R5)
    asm.b("step_done")

    asm.label("raise_current")
    asm.mov(CURRENT, R5)
    # a step of the current can be large: let the light meet it half way
    asm.bleu(R6, LIGHT, "step_done")
    asm.add(LIGHT, R6)
    asm.srli(LIGHT, LIGHT, 1)
    asm.b("step_done")

    asm.label("raise_level")
    asm.bleu(GOAL_LEVEL, LEVEL, "level_done")
    # R5 = new level: light / current, at least one step, not beyond the goal
    asm.divu(R5, LIGHT, CURRENT)
    asm.mov(R4, LEVEL)
    asm.addi(R4, R4, 1)
    asm.bgtu(R5, R4, "raise_level_limited")
    asm.mov(R5, R4)

    asm.label("raise_level_limited")
    asm.bleu(R5, GOAL_LEVEL, "raise_level_store")
    asm.mov(R5, GOAL_LEVEL)

    asm.label("raise_level_store")
    asm.mov(LEVEL, R5)
    asm.b("step_done")

    asm.label("level_done")
    asm.bne(CURRENT, GOAL_CURRENT, "pair_brighter_done")
    asm.mov(LEVEL, GOAL_LEVEL)
    asm.b("step_done")

    asm.label("pair_brighter_done")
    asm.bne(R7, LIGHT, "step_done")


def _fade_darker(asm, _hooks):
    """Follow the light downwards: the level first, then the current."""
    asm.label("darker")
    asm.bleu(LEVEL, GOAL_LEVEL, "lower_current")
    asm.bleu(GOAL_CURRENT, CURRENT, "lower_level")
    asm.li(R4, 2)
    asm.bne(DIRECTION, R4, "lower_current")

    asm.label("lower_level")
    # R5 = new level: light / current rounded up, at least one step, not beyond the goal
    asm.mov(R5, LIGHT)
    asm.add(R5, CURRENT)
    asm.addi(R5, R5, -1)
    asm.divu(R5, R5, CURRENT)
    asm.mov(R4, LEVEL)
    asm.addi(R4, R4, -1)
    asm.bleu(R5, R4, "lower_level_limited")
    asm.mov(R5, R4)

    asm.label("lower_level_limited")
    asm.bgtu(R5, GOAL_LEVEL, "lower_level_store")
    asm.mov(R5, GOAL_LEVEL)

    asm.label("lower_level_store")
    asm.mov(LEVEL, R5)
    asm.b("step_done")

    asm.label("lower_current")
    asm.bleu(CURRENT, GOAL_CURRENT, "step_done")
    # R5 = new current: light / level rounded up, at least one step, not beyond the goal
    asm.mov(R5, LIGHT)
    asm.add(R5, LEVEL)
    asm.addi(R5, R5, -1)
    asm.divu(R5, R5, LEVEL)
    asm.mov(R4, CURRENT)
    asm.addi(R4, R4, -1)
    asm.bleu(R5, R4, "lower_current_limited")
    asm.mov(R5, R4)

    asm.label("lower_current_limited")
    asm.bgtu(R5, GOAL_CURRENT, "lower_current_checked")
    asm.mov(R5, GOAL_CURRENT)

    asm.label("lower_current_checked")
    # R6 = the light with it. It must not be darker than the goal
    asm.mul(R6, LEVEL, R5)
    asm.bleu(GOAL_LIGHT, R6, "lower_current_store")
    asm.bleu(LIGHT, R6, "lower_current_store")
    asm.bne(LIGHT, GOAL_LIGHT, "step_done")

    asm.label("lower_current_store")
    asm.mov(CURRENT, R5)
    asm.bleu(LIGHT, R6, "step_done")
    asm.add(LIGHT, R6)
    asm.srli(LIGHT, LIGHT, 1)
    asm.bgtu(LIGHT, GOAL_LIGHT, "step_done")
    asm.mov(LIGHT, GOAL_LIGHT)
    asm.b("step_done")


def _fade_end(asm, hooks):
    """Leave the fade: either finished, or show the new pair."""
    asm.label("fade_done")
    # the same as the monitor's own brightness now: hand over to the original code
    asm.sh(ST_ACTIVE, STATE, R0)
    _store_pair(asm, hooks, R0, R7)
    _pop(asm, FADE_REGISTERS, FADE_FRAME)
    asm.j(hooks.backlight_update)

    asm.label("step_done")
    asm.sw(ST_LIGHT, STATE, LIGHT)
    asm.slli(R7, LEVEL, 8)
    asm.add(R7, CURRENT)
    _store_pair(asm, hooks, R7, R4)
    asm.mov(R6, LEVEL)
    asm.mov(R5, CURRENT)
    _pop(asm, FADE_REGISTERS, FADE_FRAME)
    asm.j("show_pair")


ROUTINES = (
    _unused_page,
    _set_handler,
    _set_pair,
    _level_for_setting,
    _set_light,
    _get_handler,
    _backlight_update,
    _fade_begin,
    _fade_goal,
    _fade_dark,
    _fade_light,
    _fade_opposite,
    _fade_brighter,
    _fade_darker,
    _fade_end,
)


def build(hooks):
    """Returns the machine code and the addresses of its labels."""
    asm = Assembler(hooks.free_code)
    for routine in ROUTINES:
        routine(asm, hooks)
    code = asm.assemble()
    if len(code) > hooks.free_code_size:
        raise ValueError("the code is too long: %d bytes" % len(code))
    return code, asm.labels


UNUSED_PAGE_START = bytes.fromhex("fc21ff5c")
# the original instructions end here; data follows
CODE_END = 0x31E000 - PROGRAM_BASE


def _redirect_calls(program, old_target, new_target, expected):
    """Turn every call of an original function into a call of the new code."""
    count = 0
    for offset in range(CODE_END):
        if program[offset] & 0xFC != 0xE4:
            continue
        address = PROGRAM_BASE + offset
        if program[offset : offset + 4] == encode_call(address, old_target):
            program[offset : offset + 4] = encode_call(address, new_target)
            count += 1
    if count != expected:
        raise MonitorError("unexpected code: %d calls of %06x" % (count, old_target))


def install(program, hooks):
    """Adds the commands to the unpacked main program (a bytearray)."""
    code, labels = build(hooks)
    _redirect_calls(program, hooks.set_handler, labels["set"], 2)
    _redirect_calls(program, hooks.get_handler, labels["get"], 2)
    _redirect_calls(program, hooks.backlight_update, labels["backlight_update"], 1)
    offset = hooks.free_code - PROGRAM_BASE
    if program[offset : offset + 4] != UNUSED_PAGE_START:
        raise MonitorError("unexpected code in the unused menu page")
    program[offset : offset + len(code)] = code
