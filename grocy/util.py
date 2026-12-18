"""Small helpers shared across the code base."""

from __future__ import annotations

import os
import re
import time
from datetime import date, datetime, timedelta

_last_uniqid = 0


def uniqid(prefix: str = "") -> str:
    """Equivalent of PHP's uniqid(): 13 hex chars derived from the current time (monotonic)."""
    global _last_uniqid
    now = int(time.time() * 1_000_000)
    if now <= _last_uniqid:
        now = _last_uniqid + 1
    _last_uniqid = now
    sec, usec = divmod(now, 1_000_000)
    return f"{prefix}{sec:08x}{usec:05x}"


def random_hex(nbytes: int) -> str:
    return os.urandom(nbytes).hex()


def today() -> str:
    return date.today().isoformat()


def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def days_from_today(days: int) -> str:
    return (date.today() + timedelta(days=int(days))).isoformat()


NEVER_DUE = "2999-12-31"

_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def is_iso_date(value) -> bool:
    if not isinstance(value, str) or not _ISO_DATE.match(value):
        return False
    try:
        datetime.strptime(value, "%Y-%m-%d")
        return True
    except ValueError:
        return False


def is_iso_datetime(value) -> bool:
    if not isinstance(value, str):
        return False
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            datetime.strptime(value, fmt)
            return True
        except ValueError:
            pass
    return False


def is_numeric(value) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return True
    if isinstance(value, str):
        try:
            float(value)
            return True
        except ValueError:
            return False
    return False


def to_bool(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "on", "yes")
    return bool(value)


def find(rows, key, value):
    for row in rows:
        if row.get(key) == value:
            return row
    return None


class GrocyError(Exception):
    """A business rule violation, reported to API clients as HTTP 400."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status
