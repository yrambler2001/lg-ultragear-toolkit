"""Setting the light with DDC/CI: the monitor's own brightness and the commands of the patch."""

from .errors import MonitorError
from .light_command import LIGHT_OFF, MAX_LIGHT, MIN_LEVEL
from .monitor import VCP_BRIGHTNESS, VCP_LIGHT, VCP_PAIR

SHORT_WAIT = 0.05
NO_PAIR = 0


def set_brightness(monitor, brightness):
    """The monitor's own setting: whole numbers from 0 to 100."""
    if not 0 <= brightness <= 100:
        raise MonitorError("rough is 0 to 100")
    monitor.set_vcp(VCP_BRIGHTNESS, brightness)


def _set_confirmed(monitor, code, value):
    """Send, read back, and repeat if the message got lost."""
    for _ in range(4):
        monitor.set_vcp(code, value, SHORT_WAIT)
        answer = monitor.get_vcp_fast(code).value
        if answer == value:
            return
    raise MonitorError("the monitor reports %d instead of %d" % (answer, value))


def set_light(monitor, position):
    """The monitor fades to this position on the brightness scale, 0 to 100 with decimals."""
    if not 0 <= position <= 100:  # also refuses "not a number"
        raise MonitorError("precise is 0 to 100, decimals allowed")
    _set_confirmed(monitor, VCP_LIGHT, round(position * 100))


def release_light(monitor):
    """Back to the monitor's own brightness.

    After set_pair the light command answers "off" already, so reading it back would not show a lost
    message. It shows only in the light itself, which must start to change.
    """
    before = monitor.get_vcp_fast(VCP_PAIR).value
    for _ in range(6):
        monitor.set_vcp(VCP_LIGHT, LIGHT_OFF, SHORT_WAIT)
        if before == NO_PAIR:
            _set_confirmed(monitor, VCP_LIGHT, LIGHT_OFF)
            return
        for _ in range(3):
            if monitor.get_vcp_fast(VCP_PAIR).value != before:
                return
    raise MonitorError("the monitor does not go back to its own brightness; cutting its power does")


def set_pair(monitor, level, current):
    """Level and LED current at once, without a fade."""
    in_range = MIN_LEVEL <= level <= 255 and 0 <= current <= 255
    if not in_range or level * current > MAX_LIGHT:
        raise MonitorError("level 20-255, current 0-255, level x current at most %d" % MAX_LIGHT)
    _set_confirmed(monitor, VCP_PAIR, level << 8 | current)


def describe_light(monitor) -> str:
    """The present state of the light command, for people."""
    pair = monitor.get_vcp(VCP_PAIR)
    if pair.value == NO_PAIR:
        return "off"
    text = "level %d, current %d" % (pair.high, pair.low)
    position = monitor.get_vcp(VCP_LIGHT).value
    return text if position == LIGHT_OFF else "%.2f, %s" % (position / 100, text)
