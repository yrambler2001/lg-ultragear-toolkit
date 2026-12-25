"""Exceptions that the command line tools report without a traceback."""


class MonitorError(Exception):
    """Something the user has to know about; the message says what happened."""


class NoMonitorFound(MonitorError):
    """The monitor is not connected, or does not show its USB device (yet)."""
