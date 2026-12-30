"""Operator new-opening hours; closing, fills and protection remain independent."""

from datetime import datetime
from zoneinfo import ZoneInfo

WINDOW = "BEIJING_0900_2300"


def validate_new_open_watch_window(value: object) -> str | None:
    if value is not None and value != WINDOW:
        raise ValueError("UNSUPPORTED_NEW_OPEN_WATCH_WINDOW")
    return value


def new_open_allowed(window: str | None, now: datetime) -> bool:
    validate_new_open_watch_window(window)
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("NEW_OPEN_WATCH_CLOCK_REQUIRES_TIMEZONE")
    return window is None or 9 <= now.astimezone(ZoneInfo("Asia/Shanghai")).hour < 23
